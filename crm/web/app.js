/* Relationship Console — a static client of /api/cms/v1 and /api/crm/v1.
   No business logic lives here: every figure is rendered straight from the API. */

const CMS = "/api/cms/v1";
const CRM = "/api/crm/v1";

const state = {
  view: "support",
  customer: null,
  profile: null,
  accountId: null,
  context: null,
  programId: null,
  feePolicies: [],
  blockDefinitions: [],
  ledger: [],
  pendingAuthorisation: null,
  pendingQuote: null,
  pendingForeclosure: null,
  requests: [],
  requestFilter: "ALL",
  showSystemBooks: false,
};

/* ---------------- primitives ---------------- */

const $ = (sel, root = document) => root.querySelector(sel);

function esc(value) {
  if (value === null || value === undefined) return "";
  return String(value)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}

const inr = new Intl.NumberFormat("en-IN", {
  style: "currency", currency: "INR", minimumFractionDigits: 2,
});

const money = (paise) => (paise === null || paise === undefined ? "—" : inr.format(paise / 100));

function rupeesToPaise(value) {
  const n = Number(String(value).replace(/,/g, ""));
  if (!Number.isFinite(n) || n < 0) return null;
  return Math.round(n * 100);
}

function shortDate(value) {
  if (!value) return "—";
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? esc(value)
    : d.toLocaleDateString("en-IN", { day: "2-digit", month: "short", year: "numeric" });
}

function shortDateTime(value) {
  if (!value) return "—";
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? esc(value)
    : d.toLocaleString("en-IN", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" });
}

function toneForStatus(status) {
  const s = String(status || "").toUpperCase();
  // DLS §5.3 — one semantic tone per state, no ad-hoc colours.
  if (["ACTIVE", "OPEN", "PAID", "TOTAL_PAID", "OVERDUE_TOTAL_PAID", "RESOLVED",
       "COMPLETED", "ACTIVATED", "CURRENT", "POSTED", "STP", "ANSWERED"].includes(s)) return "ok";
  if (["DRAFT", "QUOTED", "GENERATED", "EOD", "SOD", "NSTP"].includes(s)) return "brand";
  if (["SUPERSEDED", "RETIRED", "ARCHIVED", "CLOSED", "CANCELLED", "EXPIRED",
       "WITHDRAWN"].includes(s)) return "muted";
  if (["UNPAID", "MINIMUM_PAID", "OVERDUE_MINIMUM_PAID", "CARRY_FORWARD", "NOT_POSTED",
       "DELINQUENT", "PARTIALLY_PAID", "PENDING_APPROVAL", "PENDING_CUSTOMER",
       "TEMP_BLOCKED", "CRM_TEMP_BLOCKED", "NPA", "AUTHORISED", "PARTIALLY_WAIVED"].includes(s)) return "warn";
  if (["OVERDUE", "REJECTED", "CANCELLED", "USER_CLOSED", "FRAUD_CLOSED", "PERM_BLOCKED",
       "WRITE_OFF", "REVERSED", "FORECLOSED"].includes(s)) return "bad";
  return "";
}

const ACRONYMS = new Set([
  "EMI", "GST", "CGST", "SGST", "IGST", "UPI", "DPD", "NPA", "TAD", "MAD",
  "EOD", "SOD", "STP", "NSTP", "LPC", "OTS", "ATM", "POS", "KYC", "FX",
  "INR", "CIF", "CRM", "CMS", "OTB", "APR", "ROI", "PG", "B30", "B60", "B90",
]);

function humanize(value) {
  if (value === null || value === undefined || value === "") return "—";
  const raw = String(value);
  // Keep prefixed internal IDs intact. The suffix must look like an id: without
  // that, ordinary parameter names such as fee_type or bill_type were mistaken
  // for ids and shown raw. Case-sensitive: ids are lowercase, while uppercase
  // codes such as LOAN_INSTALLMENT or FEE_RECEIVABLE must still be humanized.
  if (/^(acc|cust|rel|cli|prd|prog|card|lim|vch|ent|led|auth|stl|bill|fee|wv|pol|blk|loan|emi|fcl|dlq|bkt|op|sr|qte|sim|day|job|dsp|evt|ots|team|usr)_[0-9a-z]{10,}$/.test(raw)) {
    return raw;
  }
  return raw
    .replace(/_/g, " ")
    .split(/\s+/)
    .map((w) => {
      const upper = w.toUpperCase();
      if (ACRONYMS.has(upper)) return upper;
      if (/^\d/.test(w)) return w;
      return w.charAt(0).toUpperCase() + w.slice(1).toLowerCase();
    })
    .join(" ");
}

const SHORT_REQUEST_TYPES = {
  FEE_WAIVER: "Fee Waiver",
  EMI_INTEREST_WAIVER: "Interest Waiver",
  INTEREST_WAIVER: "Interest Waiver",
  CARD_BLOCK: "Card Block",
  CARD_UNBLOCK: "Card Unblock",
  CARD_REPLACEMENT: "Card Replace",
  SUPPLEMENTARY_CARD: "Supp Card",
  ADDON_CARD: "Add-On Card",
  LIMIT_INCREASE: "Limit Increase",
  ACCOUNT_CLOSURE: "Account Close",
  LOAN_CONVERSION: "EMI Convert",
  LOAN_FORECLOSURE: "Foreclosure",
  LOAN_CANCELLATION: "Loan Cancel",
  ADDRESS_CHANGE: "Address Change",
  SURPLUS_WITHDRAWAL: "Surplus Payout",
  CHARGEBACK: "Chargeback",
  FRAUD: "Fraud",
  INCORRECT_CHARGE: "Wrong Charge",
  BUREAU_DISPUTE: "Bureau Dispute",
  SERVICE_QUALITY: "Service Issue",
  OUTSTANDING_BALANCE: "Balance",
  BILLED_OUTSTANDING: "Billed Balance",
  UNBILLED_OUTSTANDING: "Unbilled Spend",
  TOTAL_AMOUNT_DUE: "Total Due",
  MINIMUM_AMOUNT_DUE: "Minimum Due",
  DUE_DATE: "Due Date",
  AVAILABLE_LIMIT: "Limit Query",
  TRANSACTIONS: "Transactions",
  STATEMENT: "Statement",
  LAST_PAYMENT: "Last Payment",
  EMI_SCHEDULE: "EMI Schedule",
  LOAN_OUTSTANDING: "Loan Balance",
  LOAN_ELIGIBILITY: "Loan Eligibility",
  CARD_STATUS: "Card Status",
  DELINQUENCY_STATUS: "Delinquency",
  FEE_EXPLANATION: "Fee Query",
  TICKET_STATUS: "Ticket Status",
  SURPLUS_BALANCE: "Surplus Query",
  BILLING_QUERY: "Billing Query",
  TRANSACTION_QUERY: "Transaction Query",
  LIMIT_QUERY: "Limit Query",
  CARD_STATUS_QUERY: "Card Status",
  GENERAL_QUERY: "General Query",
};

function shortRequestType(code) {
  if (!code) return "—";
  if (SHORT_REQUEST_TYPES[code]) return SHORT_REQUEST_TYPES[code];
  const words = humanize(code).split(" ");
  return words.slice(0, 2).join(" ");
}

const badge = (text, tone) => `<span class="badge ${tone || toneForStatus(text)}">${esc(humanize(text))}</span>`;

let toastTimer = null;
function toast(message, kind = "") {
  const node = $("#toast");
  node.textContent = message;
  node.className = `toast is-open ${kind}`;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { node.className = "toast"; }, 4600);
}

function currentActor() {
  return $("#operator-select")?.value || "crm.agent";
}

function makeIdempotencyKey() {
  return "ui_" + (crypto.randomUUID ? crypto.randomUUID() : String(Date.now()) + Math.random().toString(36).slice(2));
}

function setLastOperation(opId) {
  if (!opId) return;
  const chip = $("#last-op-chip");
  if (!chip) return;
  chip.hidden = false;
  chip.dataset.opId = opId;
  chip.textContent = `op: ${opId.slice(0, 12)}…`;
}

async function api(path, options = {}) {
  const method = (options.method || "GET").toUpperCase();
  const headers = {
    "Content-Type": "application/json",
    "X-Actor": options.actor || currentActor(),
  };
  if (window.__UNHOLD_SESSION__?.token) {
    headers["Authorization"] = `Bearer ${window.__UNHOLD_SESSION__.token}`;
  }
  if (method !== "GET" && method !== "HEAD") {
    headers["Idempotency-Key"] = options.idempotencyKey || makeIdempotencyKey();
  }
  let res;
  try {
    res = await fetch(path, {
      method,
      headers,
      body: options.body ? JSON.stringify(options.body) : undefined,
    });
  } catch {
    const error = new Error("Can't reach the server. Check your connection and try again.");
    error.code = "NETWORK";
    throw error;
  }
  const text = await res.text();
  let payload = null;
  try { payload = text ? JSON.parse(text) : null; } catch { payload = null; }
  if (!res.ok) {
    // Proxy pages and crashes are not JSON: never show their body to the user.
    const fallback = res.status === 403 ? "Your role does not allow this action."
      : res.status >= 500 ? "Something went wrong on the server. Try again in a moment."
      : `The request failed (${res.status}).`;
    const err = payload && payload.error ? payload.error : { code: `HTTP_${res.status}`, message: fallback };
    const error = new Error(err.message || "request failed");
    error.code = err.code;
    error.details = err.details;
    throw error;
  }
  if (payload && payload.operation_id) {
    setLastOperation(payload.operation_id);
  }
  return payload;
}

/* The facts an operator needs from an API result, without reading JSON. */
function resultFacts(data) {
  if (!data || typeof data !== "object") return [];
  const rows = [];
  const req = data.request || data.service_request;
  if (req && typeof req === "object") {
    const num = req.request_number || req.number;
    if (num) rows.push(["Request", `#${num}`]);
    if (req.type || req.catalogue_code) rows.push(["Type", humanize(req.type || req.catalogue_code)]);
    if (req.status) rows.push(["Status", humanize(req.status)]);
    if (req.resolution_reason) rows.push(["Note", req.resolution_reason]);
  }
  const skip = new Set(["replayed", "operation_id", "request", "service_request"]);
  for (const [k, v] of Object.entries(data)) {
    if (rows.length >= 8) break;
    if (skip.has(k) || v === null || v === undefined || typeof v === "object" || k.endsWith("_id")) continue;
    const text = k.endsWith("_paise") ? money(v) : typeof v === "boolean" ? (v ? "Yes" : "No")
      : /^[A-Z0-9_]+$/.test(String(v)) ? humanize(String(v)) : String(v);
    rows.push([humanize(k.replace(/_paise$/, "")), text]);
  }
  if (data.replayed) rows.unshift(["Note", "Already done: this was a repeat of an earlier submission"]);
  return rows;
}

function showModal(title, data) {
  const facts = resultFacts(data);
  $("#modal-title").textContent = title;
  $("#modal-body").innerHTML = (facts.length
    ? facts.map(([k, v]) => `<div class="kv"><span class="k">${esc(k)}</span><span class="v">${esc(v)}</span></div>`).join("")
    : `<p class="hint">Done.</p>`)
    + `<details class="tech-details"><summary>Technical details</summary><pre class="code-block">${esc(JSON.stringify(data, null, 2))}</pre></details>`;
  $("#modal").hidden = false;
}

function showHtmlModal(title, html) {
  $("#modal-title").textContent = title;
  $("#modal-body").innerHTML = html;
  $("#modal").hidden = false;
}

function closeModal() {
  const m = $("#modal");
  if (m) m.hidden = true;
}

function confirmDialog({
  title = "Confirm Action",
  message = "Are you sure you want to proceed?",
  confirmLabel = "Confirm",
  danger = false,
  requireRemarks = false,
  defaultRemarks = "",
  remarksPlaceholder = "Enter remarks…",
  detailHtml = "",
} = {}) {
  return new Promise((resolve) => {
    let backdrop = document.getElementById("confirm-modal");
    if (!backdrop) {
      backdrop = document.createElement("div");
      backdrop.id = "confirm-modal";
      backdrop.className = "modal-backdrop";
      backdrop.style.zIndex = "80";
      document.body.appendChild(backdrop);
    }
    backdrop.hidden = false;
    backdrop.innerHTML = `
      <div class="modal" role="dialog" aria-modal="true" style="max-width:${detailHtml ? 560 : 480}px">
        <div class="modal-head">
          <h2>${esc(title)}</h2>
          <button class="btn btn-quiet btn-sm" type="button" data-confirm-cancel="1">Close</button>
        </div>
        <div class="modal-content">
          <p style="margin:0 0 14px;color:var(--ink-soft);font-size:13.5px;line-height:1.5">${esc(message)}</p>
          ${detailHtml}
          ${requireRemarks ? `
            <div class="field" style="margin-bottom:14px">
              <label>Remarks (required)</label>
              <input id="confirm-remarks-input" value="${esc(defaultRemarks)}" placeholder="${esc(remarksPlaceholder)}" />
            </div>` : ""}
          <div class="btn-row" style="justify-content:flex-end">
            <button class="btn btn-secondary" type="button" data-confirm-cancel="1">Cancel</button>
            <button class="btn ${danger ? "btn-danger" : ""}" type="button" data-confirm-ok="1">${esc(confirmLabel)}</button>
          </div>
        </div>
      </div>`;

    const cleanup = (result) => {
      backdrop.hidden = true;
      backdrop.innerHTML = "";
      resolve(result);
    };
    backdrop.querySelectorAll("[data-confirm-cancel]").forEach((btn) =>
      btn.addEventListener("click", () => cleanup({ confirmed: false, remarks: "" }))
    );
    backdrop.querySelector("[data-confirm-ok]").addEventListener("click", () => {
      const inp = backdrop.querySelector("#confirm-remarks-input");
      const remarks = inp ? inp.value.trim() : "";
      if (requireRemarks && !remarks) {
        toast("Remarks are required to proceed.", "error");
        inp?.focus();
        return;
      }
      cleanup({ confirmed: true, remarks });
    });
    if (requireRemarks) backdrop.querySelector("#confirm-remarks-input")?.focus();
  });
}

async function syncOperatorSelect(users) {
  const sel = $("#operator-select");
  if (!sel) return;
  try {
    const list = users || (await api(`${CMS}/admin/users`)).items || [];
    if (!list.length) return;
    const prev = sel.value;
    sel.innerHTML = list.map((u) =>
      `<option value="${esc(u.user_code)}">${esc(u.user_code)} (${esc(u.effective_role_name || u.full_name)})</option>`
    ).join("");
    if (list.some((u) => u.user_code === prev)) {
      sel.value = prev;
    }
  } catch { /* ignore if not ready */ }
}

/* ---------------- shell ---------------- */

document.querySelectorAll(".nav-item").forEach((btn) => {
  const view = btn.dataset.view;
  if (view && !btn.querySelector(".nav-ext")) {
    const ext = document.createElement("span");
    ext.className = "nav-ext";
    ext.setAttribute("role", "button");
    ext.setAttribute("title", `Open ${btn.getAttribute("title") || view} in new tab`);
    ext.setAttribute("aria-label", `Open ${btn.getAttribute("title") || view} in new tab`);
    ext.innerHTML = "&#8599;";
    ext.addEventListener("click", (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      const targetUrl = btn.getAttribute("href") ? new URL(btn.getAttribute("href"), window.location.href).href : `${window.location.pathname}#/${view}`;
      window.open(targetUrl, "_blank", "noopener");
    });
    btn.appendChild(ext);
  }
  btn.addEventListener("click", (ev) => {
    // Allow Cmd+Click / Ctrl+Click / Shift+Click to open in a new tab without switching this tab.
    if (ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.button === 1) return;
    ev.preventDefault();
    setView(btn.dataset.view);
  });
});

function canModule(modKey) {
  const p = state.access?.permissions;
  if (!p) return false;
  if (modKey.startsWith("cv-")) {
    const alt = "of-" + modKey.slice(3);
    return Boolean(p[modKey]?.enabled || p[alt]?.enabled);
  }
  if (!(modKey in p)) return false;
  return Boolean(p[modKey]?.enabled);
}

function canFeature(modKey, featKey) {
  const p = state.access?.permissions;
  if (!p) return false;
  return Boolean(p[modKey]?.enabled && p[modKey]?.features?.[featKey]);
}

async function loadActorAccess() {
  try {
    state.access = await api(`${CMS}/admin/access/${encodeURIComponent(currentActor())}`);
    document.querySelectorAll(".nav-item").forEach((btn) => {
      const mod = btn.dataset.view;
      btn.hidden = !canModule(mod);
    });
    const firstVisible = Array.from(document.querySelectorAll(".nav-item")).find((b) => !b.hidden);
    if (!firstVisible) {
      document.querySelectorAll(".view").forEach((v) => { v.hidden = true; });
      let banner = document.getElementById("no-access-banner");
      if (!banner) {
        banner = document.createElement("div");
        banner.id = "no-access-banner";
        banner.className = "card";
        banner.style.margin = "32px auto";
        banner.style.maxWidth = "540px";
        banner.innerHTML = `<h2>No Access Assigned</h2>
          <p class="hint">Your user account currently has no role or permissions assigned. Contact your Platform Admin to assign a role or team.</p>`;
        document.querySelector("main")?.appendChild(banner);
      }
      banner.hidden = false;
    } else {
      const banner = document.getElementById("no-access-banner");
      if (banner) banner.hidden = true;
      if (!canModule(state.view)) setView(firstVisible.dataset.view);
    }
    syncOperatorSelect();
  } catch (e) {
    state.access = null;
  }
}

$("#operator-select")?.addEventListener("change", async () => {
  await loadActorAccess();
  setView(state.view);
  if (state.accountId && state.view === "support") renderAccountPanel();
  toast(`Switched actor to ${currentActor()}`, "ok");
});

const DASHBOARDS = {
  crm: { label: "CRM workspace", first: "support" },
  simulator: { label: "Simulator", first: "simulator" },
  unhold: { label: "Voice Agent", first: "agents" },
};

function setDashboard(name) {
  if (!DASHBOARDS[name]) return;
  state.dashboard = name;
  document.querySelectorAll(".dash-btn").forEach((b) =>
    b.classList.toggle("is-active", b.dataset.dashboard === name));
  const railLabel = document.getElementById("rail-label");
  if (railLabel) railLabel.textContent = DASHBOARDS[name].label;
  document.querySelectorAll(".nav-item").forEach((b) => {
    b.hidden = b.dataset.dash !== name;
  });
  setView(DASHBOARDS[name].first);
}

function setView(view) {
  if (!canModule(view)) {
    toast("Access denied: this module is disabled for the active operator.", "error");
    return;
  }
  state.view = view;
  document.querySelectorAll(".nav-item").forEach((b) =>
    b.classList.toggle("is-active", b.dataset.view === view));
  document.querySelectorAll(".view").forEach((v) =>
    v.classList.toggle("is-active", v.id === `view-${view}`));
  if (view === "requests") loadRequests();
  if (view === "batch") { state.selectedDayType = null; renderBatch(); }
  if (view === "simulator") renderSimulator();
  if (view === "programs") { state.selectedProgramId = null; renderPrograms(); }
  if (view === "policies") { state.selectedPolicyId = null; renderPolicies(); }
  if (view === "agent-policies" && typeof renderAgentPolicies === "function") renderAgentPolicies();
  if (view === "agents") renderAgents();
  if (view === "calls") renderCalls();
  if (view === "footprint") renderFootprint();
  if (view === "blocks") { state.blocksSelectedAccountId = null; renderBlocks(); }
  if (view === "collections") { state.collectionsSelectedAccountId = null; renderCollections(); }
  if (view === "block-defs") renderBlockDefs();
  if (view === "operations") renderOperations();
  if (view === "admin") renderAdmin();
}

const search = $("#search");
let searchTimer = null;
if (search) {
  search.addEventListener("input", () => {
    clearTimeout(searchTimer);
    const q = search.value.trim();
    if (!q) { closeSearch(); return; }
    searchTimer = setTimeout(() => runSearch(q), 180);
  });
}
document.addEventListener("click", (e) => { if (!e.target.closest(".search")) closeSearch(); });

async function runSearch(q) {
  const box = $("#search-results");
  if (!box) return;
  if (/^#?\d+$/.test(q.trim())) {
    try {
      const found = await api(`${CMS}/search?q=${encodeURIComponent(q)}`);
      if (found.match) {
        const m = found.match;
        const label = `${m.kind.replace(/_/g, " ")} #${m.number}`;
        box.innerHTML = `<div class="search-result" data-open-record="${esc(m.customer_id || "")}"
          data-open-account="${esc(m.account_id || "")}">
          <div class="sr-name">${esc(label)}</div>
          <div class="sr-meta">${esc(m.record_id || "")}</div></div>`;
      } else {
        box.innerHTML = `<div class="search-result"><span class="muted">${esc(found.reason || "No match.")}</span></div>`;
      }
      box.classList.add("is-open");
    } catch (e) { toast(e.message, "error"); }
    return;
  }
  try {
    const data = await api(`${CMS}/customers?q=${encodeURIComponent(q)}`);
    box.innerHTML = data.items.length
      ? data.items.map((c) => `
        <div class="search-result" data-customer="${esc(c.customer_id)}">
          <div class="sr-name">${esc(c.full_name)}</div>
          <div class="sr-meta">${esc(c.customer_cif)} · ${esc(c.mobile_number)} · ${esc(c.program_id)}</div>
        </div>`).join("")
      : `<div class="search-result"><span class="muted">No customer matched.</span></div>`;
    box.classList.add("is-open");
  } catch (e) { toast(e.message, "error"); }
}

function closeSearch() { $("#search-results")?.classList.remove("is-open"); }

document.addEventListener("click", async (e) => {
  const result = e.target.closest(".search-result[data-customer]");
  if (result) { closeSearch(); if (search) search.value = ""; await toggleExpandCustomer(result.dataset.customer); return; }
  const row = e.target.closest("[data-customer-row]");
  if (row) { await toggleExpandCustomer(row.dataset.customerRow); return; }
  const quick = e.target.closest("#quick-customers [data-customer]");
  if (quick) await toggleExpandCustomer(quick.dataset.customer);
});

/* ---------------- selection ---------------- */

function renderCustomerProfileCard(customer, relationship, addresses, ovds) {
  const addrList = addresses || [];
  const ovdList = ovds || [];
  const perm = addrList.find((a) => a.type === "PERMANENT") || addrList[0];
  const curr = addrList.find((a) => a.type === "CURRENT");
  const fmtAddr = (a) => a ? [a.line1, a.line2, a.city, a.state, a.pincode, a.country].filter(Boolean).join(", ") : "—";

  return `
    <div class="card">
      <div class="card-head">
        <div>
          <h2>Customer Profile &amp; Overall Details</h2>
          <p class="hint">KYC, demographics, income, permanent address, and masked OVD records.</p>
        </div>
        ${badge(customer.kyc_status || "ACTIVE")}
      </div>
      <div class="grid grid-3" style="gap:12px;margin-top:8px">
        <div class="kv"><span class="k">Full Name</span><span class="v">${esc(customer.full_name || "—")}</span></div>
        <div class="kv"><span class="k">Father's Name</span><span class="v">${esc(customer.father_name || "—")}</span></div>
        <div class="kv"><span class="k">Mother's Name</span><span class="v">${esc(customer.mother_name || "—")}</span></div>
        <div class="kv"><span class="k">Date of Birth</span><span class="v">${customer.dob ? shortDate(customer.dob) : "—"}</span></div>
        <div class="kv"><span class="k">Gender</span><span class="v">${esc(humanize(customer.gender || "—"))}</span></div>
        <div class="kv"><span class="k">Nationality</span><span class="v">${esc(humanize(customer.nationality || "INDIAN"))}</span></div>
        <div class="kv"><span class="k">Mobile Number</span><span class="v mono">${esc(customer.mobile_number || "—")}</span></div>
        <div class="kv"><span class="k">Email Address</span><span class="v">${esc(customer.email || "—")}</span></div>
        <div class="kv"><span class="k">Customer CIF</span><span class="v mono">${esc(customer.customer_cif || "—")}</span></div>
        <div class="kv"><span class="k">Occupation</span><span class="v">${esc(customer.occupation || "—")}</span></div>
        <div class="kv"><span class="k">Annual Income</span><span class="v mono">${customer.annual_income_paise ? money(customer.annual_income_paise) : "—"}</span></div>
        <div class="kv"><span class="k">Relationship Ref</span><span class="v mono">${esc(relationship?.external_ref || relationship?.relationship_id || "—")}</span></div>
      </div>
      <div class="grid grid-2" style="gap:12px;margin-top:14px">
        <div class="kv"><span class="k">Permanent Address</span><span class="v">${esc(fmtAddr(perm))}</span></div>
        <div class="kv"><span class="k">Current Address</span><span class="v">${esc(curr ? fmtAddr(curr) : fmtAddr(perm))}</span></div>
      </div>
      <div style="margin-top:14px">
        <h3 style="margin-bottom:8px">Official Valid Documents (Masked OVD)</h3>
        ${ovdList.length ? `<div class="table-wrap"><table class="data">
          <thead><tr><th>Document Type</th><th>Masked Number</th><th>Valid Till</th></tr></thead>
          <tbody>${ovdList.map((o) => `
            <tr>
              <td class="strong">${esc(humanize(o.type))}</td>
              <td class="mono">${esc(o.masked_number)}</td>
              <td>${o.valid_till ? shortDate(o.valid_till) : "Lifetime / N/A"}</td>
            </tr>`).join("")}</tbody>
        </table></div>` : `<p class="hint">No OVD records captured.</p>`}
      </div>
    </div>`;
}

function renderAccountPicker() {
  const prof = state.profile;
  if (!prof) { renderLanding(); return; }
  const c = prof.customer;
  const rel = prof.relationship;
  const accounts = prof.accounts || [];

  $("#account-chip").textContent = `${c.full_name} · ${accounts.length} account${accounts.length === 1 ? "" : "s"}`;
  $("#account-chip").classList.remove("is-empty");

  $("#support-body").innerHTML = `
    <div class="ops-bar" style="margin-bottom:14px">
      <button class="btn btn-secondary btn-sm" data-a360-back-search="1">&#8592; Back to Customer Search</button>
      <div class="muted mono">${esc(c.customer_cif)} · ${esc(c.mobile_number)}</div>
    </div>

    <div class="card" style="margin-bottom:16px">
      <div class="card-head">
        <div>
          <h2>${esc(c.full_name)} — Select Account by Program</h2>
          <p class="hint">${accounts.length} account${accounts.length === 1 ? "" : "s"}. Choose one to open it.</p>
        </div>
        ${badge(c.kyc_status || "ACTIVE")}
      </div>
      <div class="grid grid-2" style="gap:14px;margin-top:10px">
        ${accounts.map((a) => `
          <div class="card" style="margin:0;border:1px solid var(--line-strong);background:var(--surface-subtle)">
            <div class="card-head" style="margin-bottom:8px">
              <div>
                <h2 style="font-size:15px">${esc(a.program_name || a.program_id)}</h2>
                <div class="muted mono" style="font-size:11.5px">
                  Account #${esc(String(a.account_number ?? "—"))} · ${esc(humanize(a.product_type || a.bill_type))}
                </div>
              </div>
              <div class="btn-row">${badge(a.account_status)} ${badge(a.account_lifecycle)}</div>
            </div>
            <div class="grid grid-3" style="gap:8px;margin:10px 0">
              <div class="kv"><span class="k">Total Limit</span><span class="v mono">${money(a.total_limit_paise)}</span></div>
              <div class="kv"><span class="k">Open to Buy</span><span class="v mono">${money(a.open_to_buy_paise)}</span></div>
              <div class="kv"><span class="k">Outstanding</span><span class="v mono strong">${money(a.balance?.total_outstanding_paise)}</span></div>
            </div>
            <div class="btn-row">
              <button class="btn btn-sm" data-pick-account="${esc(a.account_id)}">Open Account &#8594;</button>
            </div>
          </div>`).join("")}
      </div>
    </div>

    ${renderCustomerProfileCard(c, rel, prof.addresses, prof.ovds)}`;
}

async function selectCustomer(customerId, { autoOpenSingle = false } = {}) {
  try {
    state.profile = await api(`${CMS}/customers/${customerId}/profile`);
    state.customer = state.profile.customer;
    state.accountId = null;
    state.context = null;
    const accounts = state.profile.accounts || [];
    if (!accounts.length) { toast("Customer has no accounts yet.", "error"); return; }
    setView("support");
    if (autoOpenSingle && accounts.length === 1) {
      await selectAccount(accounts[0].account_id);
    } else {
      renderAccountPicker();
    }
  } catch (e) { toast(`${e.code}: ${e.message}`, "error"); }
}

async function selectAccount(accountId) {
  const changingAccount = state.accountId !== accountId;
  state.accountId = accountId;
  state.pendingAuthorisation = null;
  state.pendingQuote = null;
  state.pendingForeclosure = null;
  if (changingAccount || !state.accountTab) {
    state.accountTab = "overview";
    state.txSubTab = "postings";
    state.drill = null;
    state.drillData = null;
    state.acctLedger = null;
  }

  const context = await api(`${CRM}/accounts/${accountId}/context`);
  state.context = context;
  state.programId = context.account.program_id;
  if (!state.profile || state.profile.customer?.relationship_id !== context.customer?.relationship_id) {
    state.profile = await api(`${CMS}/customers/${context.customer.customer_id}/profile`).catch(() => state.profile);
    state.customer = context.customer;
  }

  const [fees, defs, ledger, settlements, authorisations, cycleDates] = await Promise.all([
    api(`${CMS}/programs/${encodeURIComponent(state.programId)}/fees`).catch(() => ({ items: [] })),
    api(`${CMS}/block-codes/definitions?program_id=${encodeURIComponent(state.programId)}`).catch(() => ({ items: [] })),
    api(`${CMS}/accounts/${accountId}/ledger?limit=60`).catch(() => ({ items: [] })),
    api(`${CMS}/accounts/${accountId}/settlements`).catch(() => ({ items: [] })),
    api(`${CMS}/accounts/${accountId}/authorisations`).catch(() => ({ items: [] })),
    api(`${CMS}/accounts/${accountId}/cycle-dates`).catch(() => ({ items: [] })),
  ]);
  state.cycleDates = cycleDates.items || [];
  state.nextCycleDate = cycleDates.next_cycle_date || null;
  state.feePolicies = fees.items || [];
  state.blockDefinitions = defs.items || [];
  state.ledger = ledger.items || [];
  state.settlements = settlements.items || [];
  state.authorisations = authorisations.items || [];

  await loadRecent();
  $("#account-chip").textContent = `${context.customer.full_name} · ${context.program?.program_name || ""} #${context.account.number ?? "—"}`;
  $("#account-chip").classList.remove("is-empty");

  renderSupport();
  renderOperations();
  renderBlocks();
  if (state.view === "requests") loadRequests();
}

/* ---------------- support ---------------- */

function accountSwitcher() {
  const accounts = state.profile?.accounts || [];
  if (accounts.length < 2) return "";
  return `<div class="btn-row" style="margin-bottom:14px">
    ${accounts.map((a) => `<button class="pill ${a.account_id === state.accountId ? "is-active" : ""}"
      data-account="${esc(a.account_id)}">${esc(a.program_name || a.program_id)} · #${esc(String(a.account_number ?? "—"))}</button>`).join("")}
  </div>`;
}

document.addEventListener("click", async (e) => {
  const simAction = e.target.closest("[data-sim-action]");
  if (simAction) {
    const out = document.getElementById("sim-action-out");
    const accountId = document.getElementById("sim-action-account")?.value;
    const kind = simAction.dataset.simAction;
    if (!accountId) { toast("Select an account first.", "error"); return; }
    try {
      if (kind === "card-temp" || kind === "card-perm") {
        const cards = await api(`${CMS}/accounts/${accountId}/cards`);
        const card = (cards.items || [])[0];
        if (!card) throw new Error("no card on this account");
        const mode = kind === "card-temp" ? "TEMPORARY" : "PERMANENT";
        const result = await api(`${CMS}/cards/${card.card_id}/block?mode=${mode}`, {
          method: "POST", body: { reason: "raised from the simulator" } });
        out.textContent = `${mode} block applied: ${result.alias} on •••• ${card.last_four}`;
        toast(`Card ${mode.toLowerCase()} block applied.`, "ok");
      }
      if (kind === "account-temp") {
        const result = await api(`${CMS}/accounts/${accountId}/block?mode=TEMPORARY`, {
          method: "POST", body: { reason: "raised from the simulator" } });
        out.textContent = `Temporary account block applied: ${result.alias}`;
        toast("Account temporarily blocked.", "ok");
      }
      if (kind === "convert") {
        const ledger = await api(`${CMS}/accounts/${accountId}/ledger?limit=200`);
        const purchase = (ledger.items || []).find((x) => x.ledger_code === "PRINCIPAL"
          && x.component === "PURCHASE" && x.due_amount_paise > 0);
        if (!purchase) throw new Error("no unbilled purchase to convert");
        const quote = await api(`${CMS}/accounts/${accountId}/loans/quotes`, {
          method: "POST", body: { entry_ids: [purchase.entry_id], tenure_months: 6 } });
        const converted = await api(`${CMS}/accounts/${accountId}/loans`, {
          method: "POST", body: { quote_id: quote.quote_id, consent_ref: "SIM-CONSENT" } });
        const loan = converted.loan || converted;
        out.textContent = `Loan #${loan.number} created for ${money(loan.principal_paise)} over ${loan.tenure_months} months.`;
        toast("Purchase converted to EMI.", "ok");
      }
      if (kind === "foreclose" || kind === "cancel") {
        const loans = await api(`${CMS}/accounts/${accountId}/loans`);
        const loan = (loans.items || []).find(
          (l) => ["ACTIVE", "OPEN"].includes(l.loan_status));
        if (!loan) throw new Error("no active loan on this account");
        if (kind === "cancel") {
          const result = await api(`${CMS}/loans/${loan.loan_id}/cancel`, {
            method: "POST", body: { reason: "cancelled in the simulator" } });
          out.textContent = `Loan #${loan.number} cancelled.`;
          toast("Loan cancelled.", "ok");
        } else {
          const quote = await api(`${CMS}/loans/${loan.loan_id}/foreclosure-quotes`, {
            method: "POST", body: {} });
          const executed = await api(`${CMS}/foreclosures/${quote.loan_foreclosure_id}/execute`, {
            method: "POST", body: { consent_ref: "SIM-CONSENT" } });
          out.textContent = `Loan #${loan.number} foreclosed for ${money(quote.total_payable_paise)}.`;
          toast("Loan foreclosed.", "ok");
        }
      }
      const message = out ? out.textContent : "";
      await renderSimulationDetail();
      const fresh = document.getElementById("sim-action-out");
      if (fresh && message) fresh.textContent = message;
    } catch (err) {
      const message = `${err.code || "ERROR"}: ${err.message}`;
      toast(message, "error");
      const fresh = document.getElementById("sim-action-out");
      if (fresh) fresh.textContent = message;
    }
    return;
  }
  const apportionment = e.target.closest("[data-apportionment-toggle]");
  if (apportionment) {
    state.openApportionments = state.openApportionments || {};
    const id = apportionment.dataset.apportionmentToggle;
    state.openApportionments[id] = !state.openApportionments[id];
    renderAccountPanel();
    return;
  }
  const repay = e.target.closest("[data-repayment-toggle]");
  if (repay) {
    state.openRepayments = state.openRepayments || {};
    const id = repay.dataset.repaymentToggle;
    state.openRepayments[id] = !state.openRepayments[id];
    renderAccountPanel();
    return;
  }
  const simSub = e.target.closest("[data-sim-subtab]");
  if (simSub) {
    state.simSubTab = simSub.dataset.simSubtab;
    renderAccountPanel();
    return;
  }
  const simActFilter = e.target.closest("[data-sim-act-filter]");
  if (simActFilter) {
    state.simActFilter = simActFilter.dataset.simActFilter;
    renderAccountPanel();
    return;
  }
  const simDayToggle = e.target.closest("[data-sim-day-toggle]");
  if (simDayToggle) {
    state.openSimDays = state.openSimDays || {};
    const id = simDayToggle.dataset.simDayToggle;
    state.openSimDays[id] = !state.openSimDays[id];
    renderAccountPanel();
    return;
  }
  const a360Call = e.target.closest("[data-a360-inbound-call]");
  if (a360Call) {
    const slot = document.getElementById("a360-inline-voice");
    if (!slot) return;
    if (!slot.hidden) {
      slot.hidden = true;
      slot.innerHTML = "";
      return;
    }
    const c = state.context;
    const mobile = a360Call.dataset.a360InboundCall || c?.customer?.mobile_number || "";
    const accList = c ? [{
      account_id: c.account.account_id,
      customer_name: c.customer.full_name,
      mobile,
      program_name: c.program?.program_name || c.account.program_id,
    }] : [];
    if (typeof window.renderLiveVoiceStudioHtml === "function") {
      const fpBody = document.getElementById("footprint-body");
      if (fpBody && fpBody.querySelector("#vs-phone")) fpBody.innerHTML = "";
      slot.innerHTML = window.renderLiveVoiceStudioHtml(accList);
      slot.hidden = false;
      const phoneInp = slot.querySelector("#vs-phone");
      if (phoneInp && mobile) phoneInp.value = mobile;
      const modeSel = slot.querySelector("#vs-mode");
      if (modeSel) modeSel.value = "INBOUND";
      slot.scrollIntoView({ behavior: "smooth", block: "nearest" });
    } else {
      toast("Voice studio not loaded.", "error");
    }
    return;
  }
  const block = e.target.closest("[data-a360-block]");
  if (block) {
    const [level, mode] = block.dataset.a360Block.split("|");
    openBlockModal(level, mode);
    return;
  }
  const txSub = e.target.closest("[data-tx-subtab]");
  if (txSub) { state.txSubTab = txSub.dataset.txSubtab; renderAccountPanel(); return; }
  const clearTx = e.target.closest("[data-txn-clear]");
  if (clearTx) { state.txFilters = {}; renderAccountPanel(); return; }
  const bdProg = e.target.closest("[data-block-def-program]");
  if (bdProg) { state.blockDefProgramId = bdProg.dataset.blockDefProgram; renderBlockDefs(); return; }
  const collRing = e.target.closest("[data-collections-ring-account]");
  if (collRing) {
    e.stopPropagation();
    api(`${CMS}/unhold/outbound/ring`, {
      method: "POST",
      body: {
        account_id: collRing.dataset.collectionsRingAccount,
        mode: "OUTBOUND_COLLECTIONS_OTS",
        caller_label: "Sunrise Bank · Collections",
        campaign_title: "Collections & Repayment Support",
      },
    })
      .then((res) => toast(`Ringing ${res.ring?.customer_name || "customer"} on Consumer App (${res.ring?.mobile || ""}) — pick up in /app!`, "ok"))
      .catch((err) => toast(err.message, "error"));
    return;
  }
  const collOpen = e.target.closest("[data-collections-open]");
  if (collOpen) { state.collectionsSelectedAccountId = collOpen.dataset.collectionsOpen; renderCollections(); return; }
  if (e.target.closest("[data-collections-back]")) { state.collectionsSelectedAccountId = null; renderCollections(); return; }

  const blocksOpen = e.target.closest("[data-blocks-account-open]");
  if (blocksOpen) { state.blocksSelectedAccountId = blocksOpen.dataset.blocksAccountOpen; renderBlocks(); return; }
  if (e.target.closest("[data-blocks-back]")) { state.blocksSelectedAccountId = null; renderBlocks(); return; }
  const opsSrOpen = e.target.closest("[data-ops-sr-open]");
  if (opsSrOpen && !e.target.closest("[data-ops-approve]") && !e.target.closest("[data-ops-reject]")) {
    openOpsRequestDetail(opsSrOpen.dataset.opsSrOpen);
    return;
  }
  if (e.target.closest("[data-ops-sr-back]")) { renderOperations(); return; }

  const blockProg = e.target.closest("[data-block-program]");
  if (blockProg) { state.blockProgramId = blockProg.dataset.blockProgram; renderBlocks(); return; }
  const progOpen = e.target.closest("[data-program-open]");
  if (progOpen) { state.selectedProgramId = progOpen.dataset.programOpen; renderPrograms(); return; }
  if (e.target.closest("[data-program-back]")) { state.selectedProgramId = null; renderPrograms(); return; }
  const polOpen = e.target.closest("[data-policy-open]");
  if (polOpen && !e.target.closest("[data-activate-policy]")) {
    if (polOpen.dataset.policyFromProgram) {
      state.policyProgram = polOpen.dataset.policyFromProgram;
      setView("policies");
    }
    state.selectedPolicyId = polOpen.dataset.policyOpen;
    renderPolicies();
    return;
  }
  if (e.target.closest("[data-policy-back]")) { state.selectedPolicyId = null; renderPolicies(); return; }
  const dtOpen = e.target.closest("[data-daytype-open]");
  if (dtOpen) { state.selectedDayType = dtOpen.dataset.daytypeOpen; renderBatch(); return; }
  if (e.target.closest("[data-daytype-back]")) { state.selectedDayType = null; renderBatch(); return; }

  const policyProgram = e.target.closest("[data-policy-program]");
  if (policyProgram) { state.policyProgram = policyProgram.dataset.policyProgram; state.selectedPolicyId = null; renderPolicies(); return; }
  const openCreateProg = e.target.closest("[data-program-create-open]");
  if (openCreateProg) { state.selectedProgramId = null; state.creatingProgram = true; renderPrograms(); return; }
  if (e.target.closest("[data-program-create-cancel]")) { state.creatingProgram = false; renderPrograms(); return; }
  const openCreatePol = e.target.closest("[data-policy-create-open]");
  if (openCreatePol) {
    state.selectedPolicyId = null;
    state.policyCopyDraft = null;
    state.creatingPolicy = true;
    renderPolicies();
    return;
  }
  const copyPol = e.target.closest("[data-policy-copy]");
  if (copyPol) {
    e.stopPropagation();
    const src = (state.policies || []).find((x) => x.policy_id === copyPol.dataset.policyCopy);
    if (src) {
      const isSup = (src.policy_setup_type === "SUPPORT" || src.policy_setup_type === "NON_DETERMINISTIC" || ["SUPPORT", "WAIVER", "FORECLOSURE", "CANCELLATION"].includes(src.policy_category));
      const catToCode = { WAIVER: "FEE_WAIVER", FORECLOSURE: "LOAN_FORECLOSURE", CANCELLATION: "LOAN_CANCELLATION" };
      const rawApplies = src.policy_category === "SUPPORT"
        ? String(src.rules?.applies_to_category || "SUPPORT").toUpperCase()
        : "SUPPORT";
      const normApplies = (rawApplies === "COMPLAINT" || rawApplies === "COMPLAINTS")
        ? "COMPLAINTS"
        : (rawApplies === "QUERY" || rawApplies === "QUERIES")
          ? "QUERIES"
          : "SUPPORT";
      state.policyCreateSetup = isSup ? "NON_DETERMINISTIC" : "DETERMINISTIC";
      state.policyCreateProgram = src.program_id || state.policyProgram;
      state.policyCreateApplies = normApplies;
      if (!isSup && ["FEE", "LOAN", "BILL", "BILLING_CYCLE"].includes(src.policy_category)) {
        state.policyCreateDetCat = src.policy_category;
      }
      const copiedRules = { ...(src.rules || {}) };
      if (!copiedRules.catalogue_code && catToCode[src.policy_category]) {
        copiedRules.catalogue_code = catToCode[src.policy_category];
      }
      state.policyCopyDraft = {
        source_id: src.policy_id,
        policy_code: `${src.policy_code}_COPY`,
        policy_category: src.policy_category,
        policy_name: `Copy of ${src.policy_name || humanize(src.policy_code)}`,
        rules: copiedRules,
      };
      state.selectedPolicyId = null;
      state.creatingPolicy = true;
      renderPolicies();
    }
    return;
  }
  if (e.target.closest("[data-policy-create-cancel]")) {
    state.creatingPolicy = false;
    state.policyCopyDraft = null;
    renderPolicies();
    return;
  }
  const activateProg = e.target.closest("[data-activate-program]");
  if (activateProg) {
    const res = await confirmDialog({
      title: "Approve & Activate Program",
      message: "Activating this drafted program makes it live for customer onboarding and policies. Proceed?",
      confirmLabel: "Approve & Activate",
    });
    if (!res.confirmed) return;
    try {
      await api(`${CMS}/programs/${encodeURIComponent(activateProg.dataset.activateProgram)}/activate`, { method: "POST" });
      toast("Program approved and activated.", "ok");
      renderPrograms();
    } catch (err) { toast(`${err.code || "ERROR"}: ${err.message}`, "error"); }
    return;
  }
  const activate = e.target.closest("[data-activate-policy]");
  if (activate) {
    const res = await confirmDialog({
      title: "Activate Policy Version",
      message: "Activating this policy makes it live for the program and supersedes the previous active version. Proceed?",
      confirmLabel: "Activate Policy",
    });
    if (!res.confirmed) return;
    try {
      const result = await api(`${CMS}/policies/${activate.dataset.activatePolicy}/activate`,
                               { method: "POST", body: {} });
      if (typeof setLastOperation === "function" && result?.operation_id) {
        setLastOperation(result.operation_id);
      }
      toast(`Policy activated${result?.operation_id ? ` · ${result.operation_id}` : ""}.`, "ok");
      renderPolicies();
    } catch (err) { toast(`${err.code}: ${err.message}`, "error"); }
    return;
  }
  const call = e.target.closest("[data-call-id]");
  if (call) { showCallDetail(call.dataset.callId); return; }
  const agentSessions = e.target.closest("[data-agent-sessions],[data-agent-footprint]");
  if (agentSessions) {
    setView("calls");
    renderCalls(agentSessions.dataset.agentSessions || agentSessions.dataset.agentFootprint);
    return;
  }
  const runCamp = e.target.closest("[data-run-outbound-campaigns]");
  if (runCamp) {
    api(`${CMS}/unhold/campaigns/run`, { method: "POST", body: { include_within_window: true } })
      .then((res) => {
        toast(`Queued: ${res.pre_due_created} pre-due, ${res.collections_created} collections, ${res.surplus_refund_created || 0} surplus refund, ${res.dispute_form_created || 0} dispute form.`, "ok");
        renderAgents();
      })
      .catch((err) => toast(err.message, "error"));
    return;
  }
  const callTask = e.target.closest("[data-call-outbound-task]");
  if (callTask) {
    const tid = callTask.dataset.callOutboundTask;
    api(`${CMS}/unhold/campaigns/tasks/${encodeURIComponent(tid)}/call`, { method: "POST", body: {} })
      .then((res) => {
        toast(`Outbound call completed (${res.task?.status || "DONE"}): ${res.agent_turn?.reply?.slice(0, 90) || ""}`, "ok");
        renderAgents();
      })
      .catch((err) => toast(err.message, "error"));
    return;
  }
  const dash = e.target.closest("[data-dashboard]");
  if (dash) { setDashboard(dash.dataset.dashboard); return; }
  const record = e.target.closest("[data-open-record]");
  if (record) {
    const customerId = record.dataset.openRecord;
    const accountId = record.dataset.openAccount;
    const open = async () => {
      let owner = customerId;
      if (!owner && accountId) {
        const account = await api(`${CMS}/accounts/${accountId}`);
        owner = account.customer_id;
      }
      if (owner) await selectCustomer(owner);
      if (accountId) await selectAccount(accountId);
    };
    open().catch((err) => toast(`${err.code || "ERROR"}: ${err.message}`, "error"));
    $("#search-results").classList.remove("is-open");
    return;
  }
  const btn = e.target.closest("[data-account]");
  if (btn && !btn.classList.contains("search-result")) selectAccount(btn.dataset.account);
  const tab = e.target.closest("[data-account-tab]");
  if (tab) {
    state.accountTab = tab.dataset.accountTab;
    state.drill = null;
    renderSupport();
    return;
  }
  const drill = e.target.closest("[data-drill-kind]");
  if (drill) {
    state.drill = { kind: drill.dataset.drillKind, id: drill.dataset.drillId };
    renderAccountPanel();
    return;
  }
  const back = e.target.closest("[data-drill-back]");
  if (back) {
    state.drill = null;
    renderAccountPanel();
    return;
  }
  const toggle = e.target.closest("[data-toggle-system]");
  if (toggle) { state.showSystemBooks = !state.showSystemBooks; renderSupport(); }
});

function booksCard() {
  const books = (state.context.books || []).filter(
    (b) => state.showSystemBooks || !b.system);
  return `
  <div class="card">
    <div class="card-head">
      <h2>Sub-ledgers</h2>
      <button class="btn btn-quiet btn-sm" data-toggle-system="1">
        ${state.showSystemBooks ? "Hide" : "Show"} system accounts</button>
    </div>
    <div class="table-wrap"><table class="data">
      <thead><tr><th>Ledger</th><th>Class</th><th>Normal</th><th class="num">Debits</th>
        <th class="num">Credits</th><th class="num">Balance</th></tr></thead>
      <tbody>
      ${books.map((b) => `
        <tr class="${b.system ? "" : ""}">
          <td class="strong">${esc(b.ledger_code)}${b.system
            ? `<br><span class="muted" style="font-size:10.5px">system</span>` : ""}</td>
          <td>${esc(b.account_class)}</td>
          <td class="mono">${esc(b.normal_side)}</td>
          <td class="num">${b.debit_total_paise ? money(b.debit_total_paise) : "—"}</td>
          <td class="num">${b.credit_total_paise ? money(b.credit_total_paise) : "—"}</td>
          <td class="num strong">${money(b.balance_paise)}</td>
        </tr>`).join("")}
      </tbody>
    </table></div>
    <div class="hint" style="margin-top:8px">
      Each ledger is its own book. Every voucher posts balanced debits and credits across them.
    </div>
  </div>`;
}

function ledgerCard() {
  return `
  <div class="card">
    <div class="card-head"><h2>Common ledger</h2><span class="muted mono">${state.ledger.length} entries</span></div>
    <div class="table-wrap"><table class="data">
      <thead><tr><th>Value date</th><th>Code</th><th>Type</th><th>Dr/Cr</th>
        <th class="num">Txn amount</th><th class="num">Billing amount</th>
        <th class="num">Due amount</th><th>Cycle</th><th>Bill</th></tr></thead>
      <tbody>
      ${state.ledger.slice(0, 40).map((e) => `
        <tr>
          <td>${shortDate(e.value_date || e.transaction_date)}</td>
          <td class="strong">${esc(e.transaction_code)}<br><span class="muted" style="font-size:10.5px">${esc(e.ledger_code)}</span></td>
          <td>${esc(e.transaction_type)}</td>
          <td class="mono">${e.direction === "D" ? "Dr" : "Cr"}</td>
          <td class="num">${money(e.transaction_amount_paise)}</td>
          <td class="num">${money(e.billing_amount_paise)}</td>
          <td class="num ${e.due_amount_paise ? "strong" : "muted"}">${e.due_amount_paise ? money(e.due_amount_paise) : "—"}</td>
          <td class="mono" title="${esc(e.billing_cycle_id || "")}">${e.billing_cycle_id ? esc(e.billing_cycle_id.slice(4, 10)) : "—"}</td>
          <td class="mono" title="${esc(e.bill_id || "")}">${e.bill_id ? esc(e.bill_id.slice(5, 11)) : "—"}</td>
        </tr>`).join("") || `<tr><td colspan="9" class="muted">No postings yet.</td></tr>`}
      </tbody>
    </table></div>
    <div class="hint" style="margin-top:8px">
      Due amounts are signed: debits add to what is owed, credits reduce it. Their sum is the total outstanding.
    </div>
  </div>`;
}

async function openA360ActionModal(action) {
  const c = state.context;
  if (!c) return;
  const fees = (c.fees || []).filter((f) => ["POSTED", "PARTIALLY_WAIVED"].includes(f.status));
  const cards = c.cards || [];
  const primaryCard = cards[0];
  // Authorised debit transactions (settlements linked to an authorisation)
  const settledVouchers = new Set(
    (state.settlements || []).filter((s) => s.authorisation_id).map((s) => s.voucher_id)
  );
  const authDebits = (state.ledger || []).filter(
    (e) => e.direction === "D" && ["PRINCIPAL", "CASH_PRINCIPAL"].includes(e.ledger_code) && settledVouchers.has(e.voucher_id)
  );
  const emiInterests = (state.ledger || []).filter(
    (e) => e.direction === "D" && ["EMI_INTEREST_RECEIVABLE", "EMI_INTEREST"].includes(e.ledger_code)
  );

  if (action === "waiver") {
    state.modalWaiverFees = fees;
    const first = fees[0];
    const maxInr = first ? ((first.fee_amount_paise - (first.waived_amount_paise || 0)) / 100).toFixed(2) : "";
    showHtmlModal("Log Fee Waiver", fees.length ? `
      <p class="hint" style="margin-bottom:12px">Search by Transaction / Charge ID or Fee Type. Enter an amount from INR 1 up to the remaining fee amount (cumulative waivers cannot exceed the fee).</p>
      <form data-form="a360-waiver" class="form-grid">
        <div class="field full"><label>Search Fee by Transaction / Charge ID</label>
          <input id="waiver-tx-search" class="search-input" type="search" placeholder="Type Transaction ID, Charge #, or Fee Type…" autocomplete="off" /></div>
        <div class="field full"><label>Fee or Charge</label>
          <select name="fee_charge_id" id="waiver-fee-select" required>${fees.map((f) => {
            const rem = Math.max(0, (f.fee_amount_paise || 0) - (f.waived_amount_paise || 0));
            return `<option value="${esc(f.fee_charge_id)}" data-rem="${rem}">#${esc(String(f.number || f.fee_charge_id.slice(0, 10)))} · ${esc(f.fee_type_name || humanize(f.fee_type))} · Fee ${money(f.fee_amount_paise)} (Remaining ${money(rem)})</option>`;
          }).join("")}</select></div>
        <div class="field"><label>Waiver Amount (INR, min 1)</label>
          <input name="amount" id="waiver-amount-input" type="number" step="0.01" min="1" max="${maxInr}" value="${maxInr}" required /></div>
        <div class="field"><label>Remarks</label><input name="reason" required placeholder="Customer goodwill waiver" /></div>
        <div class="full"><button class="btn" type="submit">Submit for Approval</button></div>
      </form>` : `<p class="hint">No eligible posted fees on this account.</p>`);
  } else if (action === "emi-interest-waiver") {
    state.modalEmiInterests = emiInterests;
    const first = emiInterests[0];
    const maxInr = first ? (first.transaction_amount_paise / 100).toFixed(2) : "";
    showHtmlModal("Waive EMI Interest", emiInterests.length ? `
      <p class="hint" style="margin-bottom:12px">Search by Transaction ID and enter a waiver amount from INR 1 up to the EMI interest amount.</p>
      <form data-form="a360-emi-waiver" class="form-grid">
        <div class="field full"><label>Search EMI Interest Transaction</label>
          <input id="emi-waiver-search" class="search-input" type="search" placeholder="Type Transaction ID or narrative…" autocomplete="off" /></div>
        <div class="field full"><label>EMI Interest Entry</label>
          <select name="entry_id" id="emi-waiver-select" required>${emiInterests.map((e) =>
            `<option value="${esc(e.entry_id)}" data-rem="${e.transaction_amount_paise}">#${esc(String(e.number || e.entry_id.slice(0, 10)))} · ${money(e.transaction_amount_paise)} · ${esc(e.narrative || "EMI Interest")} · ${shortDate(e.value_date)}</option>`
          ).join("")}</select></div>
        <div class="field"><label>Waiver Amount (INR, min 1)</label>
          <input name="amount" id="emi-waiver-amount" type="number" step="0.01" min="1" max="${maxInr}" value="${maxInr}" required /></div>
        <div class="field"><label>Remarks</label><input name="reason" required placeholder="EMI interest waiver remarks" /></div>
        <div class="full"><button class="btn" type="submit">Submit for Approval</button></div>
      </form>` : `<p class="hint">No EMI interest postings found on this account.</p>`);
  } else if (action === "card-block-temp" || action === "card-block-perm") {
    const mode = action === "card-block-perm" ? "PERMANENT" : "TEMPORARY";
    showHtmlModal(mode === "PERMANENT" ? "Permanent Card Block" : "Temporary Card Block", cards.length ? `
      <p class="hint" style="margin-bottom:12px">STP — executes immediately without approval. ${mode === "PERMANENT" ? "Permanent blocks are irrevocable." : "Select the card and optionally add remarks."}</p>
      <form data-form="a360-card-block" class="form-grid">
        <input type="hidden" name="mode" value="${mode}" />
        <div class="field full"><label>Select Card</label>
          <select name="card_id" required>${cards.map((k) =>
            `<option value="${esc(k.card_id)}">${esc(k.network)} •••• ${esc(k.last_four)} · ${esc(humanize(k.category))} (${esc(humanize(k.status))})</option>`).join("")}</select></div>
        <div class="field full"><label>Remarks (optional)</label>
          <input name="reason" placeholder="Optional remark for card block" /></div>
        <div class="full"><button class="btn ${mode === "PERMANENT" ? "btn-danger" : ""}" type="submit">${mode === "PERMANENT" ? "Permanently Block Card (STP)" : "Temporarily Block Card (STP)"}</button></div>
      </form>` : `<p class="hint">No cards issued on this account.</p>`);
  } else if (action === "limit") {
    showHtmlModal("Credit Limit Increase", `
      <p class="hint" style="margin-bottom:12px">Current limit: ${money(c.limits.total_paise)}. Routed to Operations for approval.</p>
      <form data-form="a360-limit" class="form-grid">
        <div class="field"><label>Requested New Limit (INR)</label>
          <input name="new_limit" type="number" step="100" min="1" required placeholder="e.g. 250000" /></div>
        <div class="field"><label>Remarks</label><input name="reason" required placeholder="Income upgrade" /></div>
        <div class="full"><button class="btn" type="submit">Submit for Approval</button></div>
      </form>`);
  } else if (action === "closure") {
    showHtmlModal("Account Closure", `
      <p class="hint" style="margin-bottom:12px">Blockers: ${(c.closure_blockers || []).length ? c.closure_blockers.map((b) => humanize(b.code)).join(", ") : "None — ready to close"}. Routed to Operations.</p>
      <form data-form="a360-close" class="form-grid">
        <div class="field full"><label>Closure Remarks</label><input name="reason" required placeholder="Customer requested closure" /></div>
        <div class="full"><button class="btn btn-danger" type="submit">Request Account Closure</button></div>
      </form>`);
  } else if (action === "card-replace") {
    showHtmlModal("Card Replacement", cards.length ? `
      <form data-form="a360-card-replace" class="form-grid">
        <div class="field full"><label>Card to Replace</label>
          <select name="card_id">${cards.map((k) =>
            `<option value="${esc(k.card_id)}">${esc(k.network)} •••• ${esc(k.last_four)} (${esc(humanize(k.status))})</option>`).join("")}</select></div>
        <div class="field full"><label>Remarks</label><input name="reason" required placeholder="Damaged chip / lost card" /></div>
        <div class="full"><button class="btn" type="submit">Request Card Replacement</button></div>
      </form>` : `<p class="hint">No cards issued on this account.</p>`);
  } else if (action === "supp-card") {
    showHtmlModal("Request Supplementary Card — Self", `
      <p class="hint" style="margin-bottom:12px">Issued to the primary cardholder (self). Submits an NSTP request to Operations for approval.</p>
      <form data-form="a360-supp-card" class="form-grid">
        <div class="field"><label>Cardholder (Primary / Self)</label><input name="holder_name" value="${esc(c.customer.full_name)}" readonly /></div>
        <div class="field"><label>Card Network</label>
          <select name="network"><option value="VISA">VISA</option><option value="MASTERCARD">Mastercard</option><option value="RUPAY">RuPay</option></select></div>
        <div class="field full"><label>Remarks (optional)</label><input name="reason" placeholder="Additional card for self" /></div>
        <div class="full"><button class="btn" type="submit">Submit for Approval</button></div>
      </form>`);
  } else if (action === "addon-card") {
    showHtmlModal("Request Add-On Card — Relative", `
      <p class="hint" style="margin-bottom:12px">Add-on cards are issued to an eligible relative of the primary holder. Submits an NSTP request to Operations.</p>
      <form data-form="a360-addon-card" class="form-grid">
        <div class="field"><label>Relative's Full Name</label><input name="holder_name" required placeholder="e.g. Riya Mehta" /></div>
        <div class="field"><label>Relationship to Primary</label>
          <select name="relationship" required><option value="SPOUSE">Spouse</option><option value="PARENT">Parent</option><option value="CHILD">Child</option><option value="SIBLING">Sibling</option></select></div>
        <div class="field"><label>Card Network</label>
          <select name="network"><option value="VISA">VISA</option><option value="MASTERCARD">Mastercard</option><option value="RUPAY">RuPay</option></select></div>
        <div class="field"><label>Remarks</label><input name="reason" required placeholder="Add-on card for relative" /></div>
        <div class="full"><button class="btn" type="submit">Submit for Approval</button></div>
      </form>`);
  } else if (action === "channel-controls") {
    const chData = await api(`${CMS}/accounts/${c.account.account_id}/channel-limits`).catch(() => ({ items: [] }));
    const chMap = Object.fromEntries((chData.items || []).map((x) => [x.channel, x]));
    const totalLimitInr = Math.floor((c.limits?.total_paise || 0) / 100);
    const valOrCap = (ch) => Math.min(totalLimitInr, Math.floor((chMap[ch]?.daily_paise || c.limits?.total_paise || 0) / 100));
    showHtmlModal("Channel Controls", primaryCard ? `
      <p class="hint" style="margin-bottom:12px">STP — toggles channel access and sets maximum channel limits immediately (capped at customer total limit: ${money(c.limits?.total_paise || 0)}).</p>
      <form data-form="a360-channel-controls" class="form-grid">
        <div class="field full"><label>Card</label>
          <select name="card_id">${cards.map((k) =>
            `<option value="${esc(k.card_id)}">${esc(k.network)} •••• ${esc(k.last_four)}</option>`).join("")}</select></div>
        <label class="rbac-feat"><input type="checkbox" name="domestic_ecom" ${primaryCard.controls?.domestic_ecom ? "checked" : ""} /> Domestic ECOM</label>
        <div class="field"><label>Online / ECOM Max Limit (INR, max ${totalLimitInr})</label>
          <input name="limit_ONLINE" type="number" min="0" max="${totalLimitInr}" value="${valOrCap("ONLINE")}" /></div>
        <label class="rbac-feat"><input type="checkbox" name="domestic_pos" ${primaryCard.controls?.domestic_pos ? "checked" : ""} /> Domestic POS</label>
        <div class="field"><label>POS Max Limit (INR, max ${totalLimitInr})</label>
          <input name="limit_POS" type="number" min="0" max="${totalLimitInr}" value="${valOrCap("POS")}" /></div>
        <label class="rbac-feat"><input type="checkbox" name="domestic_atm" ${primaryCard.controls?.domestic_atm ? "checked" : ""} /> Domestic ATM</label>
        <div class="field"><label>ATM Max Limit (INR, max ${totalLimitInr})</label>
          <input name="limit_ATM" type="number" min="0" max="${totalLimitInr}" value="${valOrCap("ATM")}" /></div>
        <label class="rbac-feat"><input type="checkbox" name="international_ecom" ${primaryCard.controls?.international_ecom ? "checked" : ""} /> International ECOM</label>
        <div class="field"><label>Contactless Max Limit (INR, max ${totalLimitInr})</label>
          <input name="limit_CONTACTLESS" type="number" min="0" max="${totalLimitInr}" value="${valOrCap("CONTACTLESS")}" /></div>
        <div class="full"><button class="btn" type="submit">Apply Channel Controls (STP)</button></div>
      </form>` : `<p class="hint">No card available on this account.</p>`);
  } else if (action === "surplus-withdrawal") {
    const surplus = c.balance?.surplus_paise || 0;
    if (surplus <= 0) {
      showHtmlModal("Withdraw Surplus to Bank", `<p class="hint">No surplus on this account.</p>`);
      return;
    }
    const benData = await api(`${CMS}/customers/${encodeURIComponent(c.customer.customer_id)}/beneficiaries`).catch(() => ({ items: [] }));
    const bens = benData.items || [];
    const hasExisting = bens.length > 0;
    showHtmlModal("Withdraw Surplus to Bank Account", `
      <div class="stat" style="margin-bottom:14px">
        <div class="stat-label">Transfer Amount (Current Surplus Balance)</div>
        <div class="stat-value" style="color:var(--green)">${money(surplus)}</div>
        <div class="stat-note">The full current surplus balance will be transferred once approved in Operations.</div>
      </div>
      <form data-form="a360-surplus-withdrawal" class="form-grid">
        <input type="hidden" name="amount_paise" value="${surplus}" />
        <div class="field full">
          <label>Beneficiary Bank Account</label>
          <select name="ben_mode" id="surplus-ben-mode">
            ${hasExisting ? `<option value="EXISTING" selected>Use Existing Saved Beneficiary (${bens.length})</option>` : ""}
            <option value="NEW" ${hasExisting ? "" : "selected"}>+ Add New Beneficiary Bank Account</option>
          </select>
        </div>
        <div class="field full" id="surplus-existing-wrap" ${hasExisting ? "" : "hidden"}>
          <label>Select Saved Bank Account</label>
          <select name="beneficiary_id">
            ${bens.map((b) => `<option value="${esc(b.beneficiary_id)}">${esc(b.bank_name)} · ${esc(b.account_number_masked)} · IFSC ${esc(b.ifsc_code)} (${esc(b.account_holder_name)})</option>`).join("")}
          </select>
        </div>
        <div class="field full" id="surplus-new-wrap" ${hasExisting ? "hidden" : ""}>
          <div class="form-grid">
            <div class="field"><label>Account Holder Name</label><input name="account_holder_name" value="${esc(c.customer.full_name)}" placeholder="e.g. Aarav Mehta" /></div>
            <div class="field"><label>Bank Name</label><input name="bank_name" placeholder="e.g. HDFC Bank" /></div>
            <div class="field"><label>Bank Account Number</label><input name="account_number" placeholder="e.g. 50100234894521" /></div>
            <div class="field"><label>IFSC Code (11 chars)</label><input name="ifsc_code" maxlength="11" placeholder="e.g. HDFC0000240" /></div>
            <div class="field"><label>Account Type</label>
              <select name="account_type"><option value="SAVINGS">Savings</option><option value="CURRENT">Current</option></select></div>
          </div>
        </div>
        <div class="field full"><label>Remarks</label><input name="reason" required value="Customer requested surplus refund to bank account" /></div>
        <div class="full"><button class="btn" type="submit">Request Surplus Transfer (${money(surplus)})</button></div>
      </form>`);
  } else if (action === "chargeback") {
    state.modalChargebackDebits = authDebits;
    const first = authDebits[0];
    const maxInr = first ? (first.transaction_amount_paise / 100).toFixed(2) : "";
    showHtmlModal("Raise Chargeback", authDebits.length ? `
      <p class="hint" style="margin-bottom:12px">Search and select an authorised debit transaction first. Chargebacks can only be raised against an authorised debit.</p>
      <form data-form="a360-chargeback" class="form-grid">
        <div class="field full"><label>Search Authorised Debit Transaction</label>
          <input id="cb-tx-search" class="search-input" type="search" placeholder="Type Transaction ID, Merchant, or Amount…" autocomplete="off" /></div>
        <div class="field full"><label>Authorised Debit Transaction</label>
          <select name="entry_id" id="cb-entry-select" required>${authDebits.map((e) =>
            `<option value="${esc(e.entry_id)}" data-max="${e.transaction_amount_paise}">#${esc(String(e.number || e.entry_id.slice(0, 10)))} · ${money(e.transaction_amount_paise)} · ${esc(e.narrative || "Purchase")} · ${shortDate(e.value_date)}</option>`
          ).join("")}</select></div>
        <div class="field"><label>Disputed Amount (INR)</label>
          <input name="amount" id="cb-amount-input" type="number" step="0.01" min="1" max="${maxInr}" value="${maxInr}" required /></div>
        <div class="field"><label>Remarks</label><input name="reason" required placeholder="Unauthorised / goods not received" /></div>
        <div class="full"><button class="btn" type="submit">Raise Chargeback</button></div>
      </form>` : `<p class="hint">No purchases on this account to dispute.</p>`);
  }
}

function renderSupport() {
  const c = state.context;
  if (!c) return;
  const bal = c.balance;
  const limits = c.limits;
  const bill = (c.bills || []).find((b) => b.is_current) || (c.bills || [])[0];
  const delinq = c.delinquency;
  const progName = c.program?.program_name || c.account.program_id;

  const actionItems = [];
  if (canFeature("support", "log_waiver")) actionItems.push(`<button class="dropdown-item" data-a360-modal="waiver">Log Fee Waiver (NSTP)</button>`);
  if (canFeature("support", "emi_interest_waiver")) actionItems.push(`<button class="dropdown-item" data-a360-modal="emi-interest-waiver">Waive EMI Interest (NSTP)</button>`);
  if (canFeature("support", "limit_increase")) actionItems.push(`<button class="dropdown-item" data-a360-modal="limit">Credit Limit Increase (NSTP)</button>`);
  if (canFeature("support", "card_block")) {
    actionItems.push(`<button class="dropdown-item" data-a360-modal="card-block-temp">Temporary Block Card (STP)</button>`);
    actionItems.push(`<button class="dropdown-item danger" data-a360-modal="card-block-perm">Permanent Block Card (STP)</button>`);
  }
  if (canFeature("support", "card_replacement")) actionItems.push(`<button class="dropdown-item" data-a360-modal="card-replace">Card Replacement (NSTP)</button>`);
  if (canFeature("support", "supplementary_card")) actionItems.push(`<button class="dropdown-item" data-a360-modal="supp-card">Supplementary Card — Self (NSTP)</button>`);
  if (canFeature("support", "addon_card")) actionItems.push(`<button class="dropdown-item" data-a360-modal="addon-card">Add-On Card — Relative (NSTP)</button>`);
  if (canFeature("support", "channel_controls")) actionItems.push(`<button class="dropdown-item" data-a360-modal="channel-controls">Channel Controls (STP)</button>`);
  if (canFeature("support", "raise_chargeback")) actionItems.push(`<button class="dropdown-item" data-a360-modal="chargeback">Raise Chargeback (NSTP)</button>`);
  if (canFeature("support", "surplus_withdrawal")) actionItems.push(`<button class="dropdown-item" data-a360-modal="surplus-withdrawal">Withdraw Surplus to Bank (NSTP)</button>`);
  if (canFeature("support", "account_closure")) actionItems.push(`<button class="dropdown-item danger" data-a360-modal="closure">Account Closure (NSTP)</button>`);

  const header = `
    <div class="ops-bar" style="margin-bottom:12px">
      <button class="btn btn-secondary btn-sm" data-a360-back-search="1">&#8592; Back to Customer Search</button>
      <div class="btn-row">
        <button class="btn btn-secondary" type="button" data-a360-inbound-call="${esc(c.customer.mobile_number || "")}" title="Launch live Inbound Call Studio pre-dialed with this customer's mobile number">
          &#128222; Inbound Call
        </button>
        ${actionItems.length ? `
          <div class="dropdown">
            <button class="btn" type="button" data-dropdown-toggle="a360-actions-menu">+ Account Actions &#9662;</button>
            <div class="dropdown-menu" id="a360-actions-menu" hidden>${actionItems.join("")}</div>
          </div>` : ""}
      </div>
    </div>
    <div id="a360-inline-voice" hidden style="margin-bottom:16px"></div>
    <div class="card" style="margin-bottom:16px">
      <div class="card-head">
        <div>
          <h2 style="margin-bottom:2px">${esc(c.customer.full_name)} · <span style="color:var(--brand)">${esc(progName)}</span></h2>
          <div class="muted" style="font-size:12px">
            Account #${esc(String(c.account.number ?? "—"))} · ${esc(c.customer.customer_cif)} · ${esc(c.customer.mobile_number)}
          </div>
        </div>
        <div class="btn-row">
          ${badge(c.account.account_status)} ${badge(c.account.account_lifecycle)}
        </div>
      </div>
      <div class="grid grid-4" style="grid-template-columns:repeat(auto-fit,minmax(min(170px, 100%), 1fr))">
        <div class="stat"><div class="stat-label">Total outstanding</div>
          <div class="stat-value">${money(bal.total_outstanding_paise)}</div>
          <div class="stat-note">Billed ${money(bal.billed_outstanding_paise)} · Unbilled ${money(bal.unbilled_outstanding_paise)}</div></div>
        <div class="stat"><div class="stat-label">Open to buy</div>
          <div class="stat-value">${money(limits.open_to_buy_paise)}</div>
          <div class="stat-note">of ${money(limits.total_paise)} · used ${money(limits.used_paise)} · holds ${money(limits.total_holds_paise)}</div></div>
        <div class="stat"><div class="stat-label">Surplus Balance</div>
          <div class="stat-value" style="${(bal.surplus_paise || 0) > 0 ? "color:var(--green)" : ""}">${money(bal.surplus_paise || 0)}</div>
          <div class="stat-note">${(bal.surplus_paise || 0) > 0 ? "Credit in customer's favour" : "No excess credit"}</div></div>
        <div class="stat"><div class="stat-label">Minimum due</div>
          <div class="stat-value">${bill && !["TOTAL_PAID", "OVERDUE_TOTAL_PAID"].includes(bill.bill_status) ? money(bill.minimum_amount_due_paise) : "—"}</div>
          <div class="stat-note">${bill ? `Due ${shortDate(bill.payment_due_date)} · ${esc(humanize(bill.bill_status))}` : "No statement yet"}</div></div>
        <div class="stat"><div class="stat-label">Delinquency</div>
          <div class="stat-value">${delinq ? `${delinq.dpd} DPD` : "0 DPD"}</div>
          <div class="stat-note">${delinq ? `${esc(humanize(delinq.bucket))} · ${money(delinq.overdue_amount_paise)}` : "Current"}</div></div>
      </div>
    </div>`;

  $("#support-body").innerHTML = `
    ${header}
    ${accountTabBar()}
    <div id="account-panel"></div>`;
  renderAccountPanel();
}

/* ---------------- account 360 tabs ---------------- */

const ACCOUNT_TABS = [
  ["overview", "Overview"], ["profile", "Customer Profile"], ["ledgers", "Ledgers"],
  ["transactions", "Transactions"], ["apportionment", "Apportionment"],
  ["delinquency", "Delinquency"], ["bills", "Bills"], ["loans", "Loans"],
  ["form-factors", "Form factors"], ["channels", "Channels"],
  ["requests", "Requests"], ["simulation", "Accruals & EOD Log"],
];

function accountTabBar() {
  return `<div class="btn-row" style="margin-bottom:14px">
    ${ACCOUNT_TABS.map(([key, label]) => `<button class="pill ${state.accountTab === key ? "is-active" : ""}"
      data-account-tab="${key}">${label}</button>`).join("")}
  </div>`;
}

function drillBar(title, subtitle = "") {
  return `<div class="card-head" style="margin-bottom:0">
    <div>
      <button class="btn btn-secondary btn-sm" data-drill-back="1">← Back</button>
      <h2 style="display:inline-block;margin-left:10px">${esc(title)}</h2>
      ${subtitle ? `<div class="muted mono" style="font-size:12px;margin-top:4px">${esc(subtitle)}</div>` : ""}
    </div>
  </div>`;
}

async function renderAccountPanel() {
  const panel = document.getElementById("account-panel");
  if (!panel || !state.context) return;
  const c = state.context;
  try {
    if (state.drill) return await renderDrill(panel, state.drill);
    switch (state.accountTab || "overview") {
      case "profile": return renderCustomerProfileTab(panel, c);
      case "ledgers": return await renderLedgersTab(panel, c);
      case "transactions": return await renderTransactionsTab(panel, c);
      case "apportionment": return await renderApportionmentTab(panel, c);
      case "delinquency": return renderDelinquencyTab(panel, c);
      case "bills": return await renderBillsTab(panel, c);
      case "loans": return await renderLoansTab(panel, c);
      case "form-factors": return await renderFormFactorsTab(panel, c);
      case "channels": return await renderChannelsTab(panel, c);
      case "requests": return await renderRequestsTab(panel, c);
      case "simulation": return await renderSimulationTimelineTab(panel, c);
      default: return renderOverviewTab(panel, c);
    }
  } catch (e) {
    panel.innerHTML = `<div class="card"><p class="hint">${esc(e.code || "ERROR")}: ${esc(e.message)}</p></div>`;
  }
}

function renderCustomerProfileTab(panel, c) {
  panel.innerHTML = renderCustomerProfileCard(
    c.customer, c.relationship, c.addresses || state.profile?.addresses, c.ovds || state.profile?.ovds
  );
}

async function renderSimulationTimelineTab(panel, c) {
  const accId = c.account.account_id;
  if (!state.simTimelineCache || state.simTimelineCache.account_id !== accId) {
    panel.innerHTML = `<div class="card"><p class="hint">Loading daily accruals, EOD processes, and activity log…</p></div>`;
    const fetched = await api(`${CMS}/accounts/${accId}/simulation-timeline`);
    state.simTimelineCache = fetched;
  }
  const data = state.simTimelineCache;
  const sim = data.simulation;
  const sum = data.summary || {};
  const sub = state.simSubTab || "all";
  const actFilter = state.simActFilter || "ALL";

  const ratePct = (bp) => bp ? `${(bp / 100).toFixed(2)}% APR` : "—";
  const tierLabel = (t) => {
    if (t === "MAD_UNPAID") return "MAD Unpaid (Delinquent)";
    if (t === "MAD_PAID") return "MAD Paid (Revolving)";
    if (t === "PRE_BILL") return "Pre-Bill";
    return t || "—";
  };
  const fmtDetails = (d) => {
    if (!d || typeof d !== "object") return "—";
    const pairs = [];
    for (const [k, v] of Object.entries(d)) {
      if (v === null || v === undefined || v === "" || k === "payload") continue;
      if (k.endsWith("_paise") && typeof v === "number") {
        pairs.push(`${humanize(k.replace(/_paise$/, ""))}: ${money(v)}`);
      } else if (Array.isArray(v)) {
        if (v.length) pairs.push(`${humanize(k)}: ${v.length}`);
      } else if (typeof v === "object") {
        continue;
      } else {
        pairs.push(`${humanize(k)}: ${String(v)}`);
      }
      if (pairs.length >= 4) break;
    }
    return pairs.join(" · ") || "—";
  };

  // Flatten per-entry accruals for immediate visibility
  const entryAccrualRows = [];
  for (const day of (data.daily_accruals || [])) {
    if (day.entries && day.entries.length) {
      for (const e of day.entries) {
        entryAccrualRows.push({ ...e, day_basis_paise: day.basis_paise, day_total_paise: day.amount_paise });
      }
    } else {
      entryAccrualRows.push({
        accrual_date: day.accrual_date,
        transaction_number: null,
        entry_id: day.financial_charge_id,
        narrative: "Account-level principal balance",
        merchant_name: null,
        ledger_code: "PRINCIPAL",
        original_amount_paise: day.basis_paise,
        due_amount_paise: day.basis_paise,
        rate_bp: day.rate_bp,
        tier: day.tier,
        accrued_amount_paise: day.amount_paise,
        charge_state: day.charge_state,
      });
    }
  }

  const accrualsHtml = `<div class="card" style="margin-bottom:16px">
    <div class="card-head">
      <div>
        <h2>Daily Accruals by Entry</h2>
        <div class="muted" style="font-size:12px;margin-top:2px">Per-entry EOD unpaid due amount and daily financial charge accrued (excludes EMI Principal)</div>
      </div>
      <span class="muted mono">${entryAccrualRows.length} entry-day rows across ${sum.accrual_days || 0} days</span>
    </div>
    ${entryAccrualRows.length ? `<div class="table-wrap"><table class="data">
      <thead><tr>
        <th>Accrual Date</th><th>Entry</th><th>Merchant / Narrative</th><th>Ledger</th>
        <th class="num">Original</th><th class="num">EOD Due Amt</th>
        <th>Rate Tier</th><th class="num">Daily Accrual</th><th>State</th>
      </tr></thead>
      <tbody>${entryAccrualRows.map((r) => `<tr>
        <td class="mono">${shortDate(r.accrual_date)}</td>
        <td class="mono">${r.transaction_number ? `#${esc(String(r.transaction_number))}` : esc((r.entry_id || "").slice(0, 12))}</td>
        <td><div class="strong">${esc(r.merchant_name || r.narrative || "—")}</div>
            ${r.merchant_name && r.narrative ? `<div class="muted" style="font-size:11px">${esc(r.narrative)}</div>` : ""}</td>
        <td class="mono">${esc(r.ledger_code || "—")}</td>
        <td class="num">${money(r.original_amount_paise || 0)}</td>
        <td class="num strong">${money(r.due_amount_paise || 0)}</td>
        <td><div>${esc(ratePct(r.rate_bp))}</div><div class="muted" style="font-size:11px">${esc(tierLabel(r.tier))}</div></td>
        <td class="num strong">${money(r.accrued_amount_paise || 0)}</td>
        <td>${badge(r.charge_state, r.charge_state === "WAIVED" ? "ok" : (r.charge_state === "LIQUIDATED" ? "warn" : "info"))}</td>
      </tr>`).join("")}</tbody>
    </table></div>` : `<p class="hint">No financial charge accruals recorded for this account (e.g. Personal Loan / EMI Principal only or zero unpaid principal).</p>`}
  </div>`;

  const openDays = state.openSimDays || {};
  const processesHtml = `<div class="card" style="margin-bottom:16px">
    <div class="card-head">
      <div>
        <h2>Daily EOD / SOD Process Status</h2>
        <div class="muted" style="font-size:12px;margin-top:2px">Every batch process executed at end-of-day and start-of-day across simulated dates</div>
      </div>
      <span class="muted mono">${(data.daily_processes || []).length} simulated day${(data.daily_processes || []).length === 1 ? "" : "s"}</span>
    </div>
    ${(data.daily_processes || []).length ? `<div class="table-wrap"><table class="data">
      <thead><tr>
        <th style="width:28px"></th><th>Business Date</th><th>Day Type</th><th>Batch Status</th>
        <th>EOD Completed</th><th>Processes Executed</th>
      </tr></thead>
      <tbody>${(data.daily_processes || []).map((d) => {
        const isOpen = Boolean(openDays[d.day_run_id]);
        const jobs = d.jobs || [];
        return `
          <tr class="row-link" data-sim-day-toggle="${esc(d.day_run_id)}">
            <td class="mono strong" style="text-align:center">${isOpen ? "−" : "+"}</td>
            <td class="mono strong">${shortDate(d.business_date)}</td>
            <td>${badge(d.day_type, d.day_type === "NORMAL" ? "info" : "warn")}</td>
            <td>${badge(d.day_run_status, d.day_run_status === "COMPLETED" ? "ok" : (d.day_run_status === "FAILED" ? "danger" : "warn"))}</td>
            <td class="mono muted">${d.eod_completed_at ? shortDateTime(d.eod_completed_at) : "—"}</td>
            <td><div style="display:flex;flex-wrap:wrap;gap:4px">${jobs.map((j) =>
              `<span class="badge ${j.job_run_status === "COMPLETED" ? "ok" : (j.job_run_status === "FAILED" ? "danger" : "warn")}" style="font-size:10px">${esc(j.job_phase)}:${esc(j.job_code)}</span>`
            ).join("")}</div></td>
          </tr>
          ${isOpen ? `<tr><td></td><td colspan="5" style="padding:0 0 12px 0">
            <table class="data" style="margin:0">
              <thead><tr><th>Seq</th><th>Phase</th><th>Process</th><th>Status</th><th>Started</th><th>Finished</th><th>Outcome</th></tr></thead>
              <tbody>${jobs.map((j) => `<tr>
                <td class="mono">${j.sequence_no}</td>
                <td class="mono">${esc(j.job_phase)}</td>
                <td class="strong mono">${esc(j.job_code)}</td>
                <td>${badge(j.job_run_status, j.job_run_status === "COMPLETED" ? "ok" : (j.job_run_status === "FAILED" ? "danger" : "warn"))}</td>
                <td class="mono muted">${j.started_at ? shortDateTime(j.started_at) : "—"}</td>
                <td class="mono muted">${j.finished_at ? shortDateTime(j.finished_at) : "—"}</td>
                <td class="muted">${esc(j.error || fmtDetails(j.result))}</td>
              </tr>`).join("")}</tbody>
            </table>
          </td></tr>` : ""}`;
      }).join("")}</tbody>
    </table></div>` : `<p class="hint">No EOD/SOD batch runs recorded for this account yet.</p>`}
  </div>`;

  const allActivities = data.activity_log || [];
  const filteredActivities = actFilter === "ALL"
    ? allActivities
    : allActivities.filter((a) => a.activity_kind === actFilter);
  const activityHtml = `<div class="card">
    <div class="card-head">
      <div>
        <h2>API &amp; Process Execution Log</h2>
        <div class="muted" style="font-size:12px;margin-top:2px">Every API called and process executed on this account with its simulation date and execution timestamp</div>
      </div>
      <div class="btn-row">
        ${[["ALL", "All"], ["API", "APIs"], ["PROCESS", "Processes"], ["EOD_JOB", "EOD Jobs"], ["SOD_JOB", "SOD Jobs"]].map(([k, lbl]) =>
          `<button class="pill ${actFilter === k ? "is-active" : ""}" data-sim-act-filter="${k}">${lbl}</button>`
        ).join("")}
      </div>
    </div>
    ${filteredActivities.length ? `<div class="table-wrap"><table class="data">
      <thead><tr>
        <th>Simulation Date</th><th>Executed Timestamp</th><th>Kind</th>
        <th>API / Process</th><th>Status</th><th>Actor</th><th>Details</th>
      </tr></thead>
      <tbody>${filteredActivities.map((a) => `<tr>
        <td class="mono strong">${a.simulation_date ? shortDate(a.simulation_date) : "—"}</td>
        <td class="mono muted">${a.executed_at ? shortDateTime(a.executed_at) : "—"}</td>
        <td>${badge(a.activity_kind, a.activity_kind === "API" ? "info" : (a.activity_kind === "PROCESS" ? "warn" : "ok"))}</td>
        <td class="mono strong">${esc(a.action_name)}${a.day_type ? ` <span class="muted" style="font-weight:400">(${esc(a.day_type)})</span>` : ""}</td>
        <td>${badge(a.status, a.status === "COMPLETED" ? "ok" : (a.status === "FAILED" ? "danger" : "warn"))}</td>
        <td class="mono muted">${esc(a.actor || "—")}</td>
        <td class="muted">${esc(fmtDetails(a.details))}</td>
      </tr>`).join("")}</tbody>
    </table></div>` : `<p class="hint">No matching API calls or processes found.</p>`}
  </div>`;

  panel.innerHTML = `
    <div class="card" style="margin-bottom:16px">
      <div class="card-head">
        <div>
          <h2>${sim ? `Simulation: ${esc(sim.simulation_name)}` : "Account Simulation &amp; EOD Timeline"}</h2>
          <div class="muted mono" style="font-size:12px;margin-top:2px">
            ${sim ? `ID: ${esc(sim.simulation_id)} · Window: ${shortDate(sim.start_date)} → ${shortDate(sim.current_date)}` : "Live / non-simulated account"}
          </div>
        </div>
        ${sim ? badge(sim.simulation_status, "ok") : badge("LIVE", "info")}
      </div>
      <div class="grid grid-4" style="margin-top:8px">
        <div class="stat"><div class="stat-label">Simulated Days</div><div class="stat-value">${sum.days_simulated || 0}</div></div>
        <div class="stat"><div class="stat-label">Accrued / Liquidated FC</div><div class="stat-value">${money((sum.total_accrued_paise || 0) + (sum.total_liquidated_paise || 0))}</div></div>
        <div class="stat"><div class="stat-label">Waived FC (Grace)</div><div class="stat-value">${money(sum.total_waived_paise || 0)}</div></div>
        <div class="stat"><div class="stat-label">APIs &amp; Processes Logged</div><div class="stat-value">${sum.activity_count || 0}</div></div>
      </div>
      <div class="btn-row" style="margin-top:12px">
        ${[
          ["all", "Show All"],
          ["accruals", `Daily Accruals (${entryAccrualRows.length})`],
          ["processes", `EOD / SOD Processes (${(data.daily_processes || []).length})`],
          ["activity", `API & Process Log (${allActivities.length})`],
        ].map(([k, lbl]) => `<button class="pill ${sub === k ? "is-active" : ""}" data-sim-subtab="${k}">${lbl}</button>`).join("")}
      </div>
    </div>
    ${sub === "all" || sub === "accruals" ? accrualsHtml : ""}
    ${sub === "all" || sub === "processes" ? processesHtml : ""}
    ${sub === "all" || sub === "activity" ? activityHtml : ""}
  `;
}

function renderOverviewTab(panel, c) {
  if (!canFeature("support", "view_details")) {
    panel.innerHTML = `<div class="card"><p class="hint">Your role can't view account details.</p></div>`;
    return;
  }
  panel.innerHTML = `
    ${limitsCard(c)}
    <div class="split" style="margin-top:16px">
      <div class="grid" style="gap:16px">${feesCard(c)}${billsCard(c)}</div>
      <div class="grid" style="gap:16px">${instrumentsCard(c)}${closuresCard(c)}</div>
    </div>`;
}

async function renderApportionmentTab(panel, c) {
  const data = await api(`${CMS}/accounts/${c.account.account_id}/apportionments?limit=200`);
  const repayments = data.repayments || [];
  if (!repayments.length) {
    panel.innerHTML = `<div class="card">
      <div class="card-head"><h2>Repayment Apportionment</h2><span class="muted mono">0 repayments</span></div>
      <p class="hint">No repayments have been apportioned on this account yet.</p>
    </div>`;
    return;
  }
  const open = state.openApportionments || {};

  const summaryOf = (rep) => {
    const impacts = rep.debit_impacts || [];
    if (!impacts.length) {
      return (rep.lines || []).map(
        (l) => `${humanize(l.component)} ${money(l.amount_paise)}`).join(" · ") || "—";
    }
    const shown = impacts.slice(0, 4).map(
      (d) => `${humanize(d.component)} ${money(d.applied_paise)}`);
    if (impacts.length > 4) shown.push(`+${impacts.length - 4} more`);
    return shown.join(" · ");
  };

  panel.innerHTML = `<div class="card">
    <div class="card-head"><h2>Repayment Apportionment</h2>
      <span class="muted mono">${repayments.length} repayment${repayments.length > 1 ? "s" : ""} · expand a row for the transactions it paid</span></div>
    <div class="table-wrap"><table class="data">
      <thead><tr><th style="width:28px"></th><th>Repayment</th><th>Applied</th>
        <th>Strategy</th><th>Transactions repaid</th><th class="num">Amount</th></tr></thead>
      <tbody>${repayments.map((rep) => {
        const isOpen = Boolean(open[rep.repayment_voucher_id]);
        const impacts = rep.debit_impacts || [];
        return `
          <tr class="row-link" data-apportionment-toggle="${esc(rep.repayment_voucher_id)}">
            <td class="mono strong" style="text-align:center">${isOpen ? "−" : "+"}</td>
            <td class="mono strong">#${esc(String(rep.voucher_number || rep.repayment_voucher_id.slice(0, 10)))}</td>
            <td>${shortDateTime(rep.applied_at)}</td>
            <td class="mono muted">${esc(humanize(rep.strategy || ""))}</td>
            <td class="muted">${esc(summaryOf(rep))}</td>
            <td class="num strong">${money(rep.total_paise)}</td>
          </tr>
          ${isOpen ? `<tr><td></td><td colspan="5" style="padding:0 0 12px 0">
            <table class="data" style="margin:0">
              <thead><tr><th>Transaction</th><th>Value date</th><th>Description</th>
                <th>Bill</th><th>Component</th><th class="num">Original</th>
                <th class="num">Applied</th><th class="num">Remaining</th></tr></thead>
              <tbody>${impacts.map((d) => `
                <tr>
                  <td class="mono">${d.transaction_number ? `#${esc(String(d.transaction_number))}` : "—"}</td>
                  <td>${d.value_date ? shortDate(d.value_date) : "—"}</td>
                  <td class="strong">${esc(d.narrative || "—")}</td>
                  <td class="mono">${d.bill_reference ? `#${esc(String(d.bill_reference))}` : "—"}</td>
                  <td>${esc(humanize(d.component))}</td>
                  <td class="num">${money(d.original_debit_paise)}</td>
                  <td class="num strong">-${money(d.applied_paise)}</td>
                  <td class="num">${money(d.remaining_after_paise)}</td></tr>`).join("")
                || `<tr><td colspan="8" class="muted">No transaction detail recorded.</td></tr>`}</tbody>
            </table>
            ${rep.narrative ? `<div class="hint" style="margin-top:8px">${esc(rep.narrative)}</div>` : ""}
          </td></tr>` : ""}`;
      }).join("")}</tbody>
    </table></div>
  </div>`;
}

function renderDelinquencyTab(panel, c) {
  const d = c.delinquency;
  const overdueBills = (c.bills || []).filter((b) =>
    ["OVERDUE", "OVERDUE_MINIMUM_PAID", "CARRY_FORWARD", "UNPAID", "MINIMUM_PAID"].includes(b.bill_status)
  );
  panel.innerHTML = `
    <div class="card" style="margin-bottom:16px">
      <div class="card-head">
        <div>
          <h2>Delinquency Status</h2>
        </div>
        ${d ? badge(d.npa_flag ? "NPA" : (d.dpd > 0 ? "DELINQUENT" : "CURRENT")) : badge("CURRENT", "ok")}
      </div>
      <div class="grid grid-4" style="margin-top:8px">
        <div class="stat"><div class="stat-label">Days Past Due</div><div class="stat-value">${d ? d.dpd : 0} DPD</div></div>
        <div class="stat"><div class="stat-label">Ageing Bucket</div><div class="stat-value">${esc(humanize(d?.bucket || "CURRENT"))}</div></div>
        <div class="stat"><div class="stat-label">Overdue Amount</div><div class="stat-value">${money(d?.overdue_amount_paise || 0)}</div></div>
        <div class="stat"><div class="stat-label">NPA Status</div><div class="stat-value">${d?.npa_flag ? "NPA" : "Standard"}</div></div>
      </div>
    </div>
    ${bucketsCard(c)}
    <div class="card" style="margin-top:16px">
      <div class="card-head"><h2>Unpaid &amp; Overdue Statements</h2><span class="muted mono">${overdueBills.length}</span></div>
      ${overdueBills.length ? `<div class="table-wrap"><table class="data">
        <thead><tr><th>Bill ID</th><th>Statement Date</th><th>Due Date</th><th class="num">TAD</th>
          <th class="num">MAD</th><th class="num">Paid</th><th>Status</th></tr></thead>
        <tbody>${overdueBills.map((b) => `
          <tr class="row-link" data-drill-kind="bill" data-drill-id="${esc(b.bill_id)}">
            <td class="mono strong">#${esc(String(b.number ?? b.bill_number))}</td>
            <td>${shortDate(b.statement_date)}</td>
            <td>${shortDate(b.payment_due_date)}</td>
            <td class="num">${money(b.total_amount_due_paise)}</td>
            <td class="num">${money(b.minimum_amount_due_paise)}</td>
            <td class="num">${money(b.amount_paid_paise)}</td>
            <td>${badge(b.bill_status)}</td>
          </tr>`).join("")}</tbody>
      </table></div>` : `<p class="hint">No unpaid or overdue statements on this account.</p>`}
    </div>`;
}

/* ledgers — strictly the 8 customer-facing ledgers */
async function renderLedgersTab(panel, c) {
  const data = await api(`${CMS}/accounts/${c.account.account_id}/ledgers`);
  const groups = data.consolidated || [];
  const main = groups.find((g) => g.group_code === "MAIN");
  const subLedgers = groups.filter((g) => g.group_code !== "MAIN");
  const total = data.balance;

  panel.innerHTML = `
    ${main ? `
    <div class="card" style="margin-bottom:16px;border-left:3px solid var(--brand)">
      <div class="card-head">
        <div>
          <h2>${esc(main.label)}</h2>
          <div class="muted" style="font-size:11.5px">${esc(main.description)}</div>
        </div>
        <div class="mono strong" style="font-size:18px">${money(main.balance_paise)}</div>
      </div>
      <div class="grid grid-4" style="margin-top:8px">
        <div class="kv"><span class="k">Total Debits</span><span class="v mono">${money(main.debit_total_paise)}</span></div>
        <div class="kv"><span class="k">Total Credits</span><span class="v mono">${money(main.credit_total_paise)}</span></div>
        <div class="kv"><span class="k">Net (Debit - Credit)</span><span class="v mono strong">${money(main.balance_paise)}</span></div>
        <div class="kv"><span class="k">Total Outstanding</span><span class="v mono strong">${money(total.total_outstanding_paise)}</span></div>
      </div>
      <div class="btn-row" style="margin-top:12px">
        <button class="btn btn-sm" data-drill-kind="ledger-group" data-drill-id="MAIN">Open Main Ledger (${main.entry_count} entries)</button>
      </div>
    </div>` : ""}
    <div class="grid grid-2" style="gap:12px">
      ${subLedgers.map((b) => `
        <div class="card" style="margin:0">
          <div class="card-head" style="border-bottom:none;padding-bottom:0">
            <div>
              <h2 style="font-size:14px">${esc(b.label)}</h2>
              <div class="muted" style="font-size:11px">${esc(humanize(b.account_class))} · ${b.entry_count} entries</div>
            </div>
            <div class="mono strong">${money(b.balance_paise)}</div>
          </div>
          <div class="grid grid-2" style="gap:0 16px;margin:8px 0">
            <div class="list-row"><span class="k">Debits</span><span class="v mono">${money(b.debit_total_paise)}</span></div>
            <div class="list-row"><span class="k">Credits</span><span class="v mono">${money(b.credit_total_paise)}</span></div>
          </div>
          <div class="btn-row">
            <button class="btn btn-secondary btn-sm" data-drill-kind="ledger-group" data-drill-id="${esc(b.group_code)}">Open ${esc(b.label)}</button>
          </div>
        </div>`).join("")}
    </div>`;
}

/* transactions — Postings, Authorisations, Settlements with Type Filter & Unified Posting Details */
async function renderTransactionsTab(panel, c) {
  const f = state.txFilters || {};
  const query = new URLSearchParams({ limit: "200", customer_only: "true" });
  if (f.q) query.set("q", f.q);
  if (f.billed) query.set("billed", f.billed === "billed" ? "true" : "false");
  if (f.from) query.set("from_date", f.from);
  if (f.to) query.set("to_date", f.to);
  if (f.merchant) query.set("merchant", f.merchant);

  const [ledgerData, authData, stlData] = await Promise.all([
    api(`${CMS}/accounts/${c.account.account_id}/ledger?${query}`).catch(() => ({ items: [] })),
    api(`${CMS}/accounts/${c.account.account_id}/authorisations?limit=100`).catch(() => ({ items: [] })),
    api(`${CMS}/accounts/${c.account.account_id}/settlements?limit=100`).catch(() => ({ items: [] })),
  ]);
  const allPostings = ledgerData.items || [];
  const allAuths = authData.items || [];
  const allSettlements = stlData.items || [];
  state.acctLedger = allPostings;
  state.authorisations = allAuths;
  state.settlements = allSettlements;
  state.txSubTab = state.txSubTab || "postings";

  const typeF = state.txTypeFilter || "ALL";
  const distinctTypes = Array.from(
    new Map(
      [...allPostings, ...allAuths, ...allSettlements]
        .filter((x) => x.numeric_code)
        .map((x) => [x.numeric_code, `${x.numeric_code} · ${x.numeric_code_label || humanize(x.transaction_type)}`])
    ).entries()
  ).sort((a, b) => a[0].localeCompare(b[0]));

  const matchType = (item) => typeF === "ALL" || item.numeric_code === typeF;
  const postings = allPostings.filter(matchType);
  const auths = allAuths.filter(matchType);
  const settlements = allSettlements.filter(matchType);
  const postingByVoucher = new Map();
  for (const e of allPostings) {
    if (e.voucher_id && !postingByVoucher.has(e.voucher_id)) postingByVoucher.set(e.voucher_id, e);
  }

  const subTabs = `
    <div class="ops-bar" style="margin-bottom:14px">
      <div class="tabs" style="margin:0;border:0;padding:0">
        <button class="tab ${state.txSubTab === "postings" ? "is-active" : ""}" data-tx-subtab="postings">Postings (${postings.length})</button>
        <button class="tab ${state.txSubTab === "authorisations" ? "is-active" : ""}" data-tx-subtab="authorisations">Authorisations (${auths.length})</button>
        <button class="tab ${state.txSubTab === "settlements" ? "is-active" : ""}" data-tx-subtab="settlements">Settlements (${settlements.length})</button>
      </div>
      <select id="tx-type-filter" class="filter-select" title="Filter by Fixed Numeric Transaction Type">
        <option value="ALL" ${typeF === "ALL" ? "selected" : ""}>All Transaction Types</option>
        ${distinctTypes.map(([code, label]) => `<option value="${esc(code)}" ${typeF === code ? "selected" : ""}>${esc(label)}</option>`).join("")}
      </select>
    </div>`;

  if (state.txSubTab === "postings") {
    panel.innerHTML = `${subTabs}
      <div class="card">
        <div class="card-head"><h2>Postings</h2>
          <span class="muted mono">${postings.length} entries</span></div>
        <form data-form="txn-filter" class="form-grid" style="margin-bottom:12px">
          <div class="field"><label>Search</label>
            <input name="q" value="${esc(f.q || "")}" placeholder="code, type, merchant or narrative" /></div>
          <div class="field"><label>Bill status</label>
            <select name="billed">
              <option value="" ${!f.billed ? "selected" : ""}>All</option>
              <option value="billed" ${f.billed === "billed" ? "selected" : ""}>Billed</option>
              <option value="unbilled" ${f.billed === "unbilled" ? "selected" : ""}>Unbilled</option>
            </select></div>
          <div class="field"><label>Merchant</label>
            <input name="merchant" value="${esc(f.merchant || "")}" /></div>
          <div class="field"><label>Value date from</label>
            <input name="from" type="date" value="${esc(f.from || "")}" /></div>
          <div class="field"><label>Value date to</label>
            <input name="to" type="date" value="${esc(f.to || "")}" /></div>
          <div class="full"><button class="btn btn-sm" type="submit">Apply filters</button>
            <button class="btn btn-secondary btn-sm" type="button" data-txn-clear="1" style="margin-left:8px">Clear</button></div>
        </form>
        <div class="table-wrap"><table class="data">
          <thead><tr><th>Code</th><th>Type</th><th>Txn Currency</th><th class="num">Txn Amount</th>
            <th>Billing Currency</th><th class="num">Billing Amount</th><th class="num">Due</th>
            <th>Book Date</th><th>Value Date</th><th>Bill Status</th><th>Merchant / Narrative</th></tr></thead>
          <tbody>${postings.map((e) => `
            <tr class="row-link" data-drill-kind="transaction" data-drill-id="${esc(e.entry_id)}">
              <td class="mono strong">${esc(e.numeric_code || "—")}</td>
              <td><div class="strong">${esc(e.numeric_code_label || humanize(e.transaction_type))}</div>
                <div class="muted mono" style="font-size:11px">#${esc(String(e.number || "—"))}</div></td>
              <td class="mono">${esc(e.transaction_currency || "INR")}</td>
              <td class="num">${money(e.transaction_amount_paise)}</td>
              <td class="mono">${esc(e.billing_currency || "INR")}</td>
              <td class="num">${money(e.billing_amount_paise)}</td>
              <td class="num strong">${money(e.due_amount_paise)}</td>
              <td class="muted">${shortDate(e.posted_at)}</td>
              <td>${shortDate(e.value_date)}</td>
              <td>${e.is_billed ? badge("BILLED", "ok") : badge("UNBILLED", "warn")}</td>
              <td>${esc(e.merchant_name || e.narrative || "—")}</td></tr>`).join("")
            || `<tr><td colspan="11" class="muted">No postings match.</td></tr>`}</tbody>
        </table></div>
      </div>`;
    return;
  }

  if (state.txSubTab === "authorisations") {
    panel.innerHTML = `${subTabs}
      <div class="card">
        <div class="card-head">
          <h2>Authorisations</h2>
          <span class="muted mono">${auths.length} authorisation holds</span>
        </div>
        <div class="table-wrap"><table class="data">
          <thead><tr><th>Code</th><th>Type &amp; Channel</th><th>Txn Currency</th><th class="num">Authorised</th>
            <th class="num">Settled</th><th class="num">Due Impact</th><th>Auth Date</th>
            <th>Expires</th><th>Status</th><th>Merchant</th></tr></thead>
          <tbody>${auths.map((a) => `
            <tr class="row-link" data-drill-kind="auth-detail" data-drill-id="${esc(a.authorisation_id)}">
              <td class="mono strong">${esc(a.numeric_code || "1004")}</td>
              <td><div class="strong">${esc(a.numeric_code_label || "Authorisation Hold")}</div>
                <div class="muted mono" style="font-size:11px">${esc(humanize(a.channel))} · #${esc(String(a.number || "—"))}</div></td>
              <td class="mono">${esc(a.currency || "INR")}</td>
              <td class="num strong">${money(a.amount_paise)}</td>
              <td class="num">${money(a.settled_amount_paise)}</td>
              <td class="num muted">— (Hold)</td>
              <td>${shortDateTime(a.authorised_at)}</td>
              <td class="muted">${shortDateTime(a.expires_at)}</td>
              <td>${badge(a.status)}</td>
              <td class="strong" style="color:var(--brand)">${esc(a.merchant_name || "—")}</td>
            </tr>`).join("") || `<tr><td colspan="10" class="muted">No authorisations match.</td></tr>`}</tbody>
        </table></div>
      </div>`;
  } else {
    panel.innerHTML = `${subTabs}
      <div class="card">
        <div class="card-head">
          <h2>Settlements</h2>
          <span class="muted mono">${settlements.length} settlements &amp; refunds</span>
        </div>
        <div class="table-wrap"><table class="data">
          <thead><tr><th>Code</th><th>Type</th><th>Txn Currency</th><th class="num">Txn Amount</th>
            <th>Billing Currency</th><th class="num">Billing Amount</th><th class="num">Due</th>
            <th>Book / Settled Date</th><th>Value Date</th><th>Bill Status</th><th>Merchant</th></tr></thead>
          <tbody>${settlements.map((s) => {
            const p = postingByVoucher.get(s.voucher_id);
            return `<tr class="row-link" data-drill-kind="stl-detail" data-drill-id="${esc(s.settlement_id)}">
              <td class="mono strong">${esc(s.numeric_code || "1001")}</td>
              <td><div class="strong">${esc(s.numeric_code_label || humanize(s.settlement_type || "SETTLEMENT"))}</div>
                <div class="muted mono" style="font-size:11px">#${esc(String(s.number || "—"))}</div></td>
              <td class="mono">${esc(s.transaction_currency || "INR")}</td>
              <td class="num strong">${money(s.amount_paise)}</td>
              <td class="mono">${esc(s.billing_currency || "INR")}</td>
              <td class="num">${money(s.billing_amount_paise ?? s.amount_paise)}</td>
              <td class="num strong">${money(s.due_amount_paise ?? p?.due_amount_paise ?? s.amount_paise)}</td>
              <td class="muted">${shortDate(s.settled_at)}</td>
              <td>${shortDate(p?.value_date || s.settled_at)}</td>
              <td>${p ? (p.is_billed ? badge("BILLED", "ok") : badge("UNBILLED", "warn")) : badge(s.status)}</td>
              <td class="strong" style="color:var(--brand)">${esc(p?.merchant_name || p?.narrative || s.merchant_name || "—")}</td>
            </tr>`;
          }).join("") || `<tr><td colspan="11" class="muted">No settlements match.</td></tr>`}</tbody>
        </table></div>
      </div>`;
  }
}

/* bills */
async function renderBillsTab(panel, c) {
  const data = await api(`${CMS}/accounts/${c.account.account_id}/bills`);
  const bills = data.items || [];
  panel.innerHTML = `<div class="card"><div class="card-head"><h2>Statements</h2>
      <span class="muted mono">${bills.length}</span></div>
    <div class="table-wrap"><table class="data">
      <thead><tr><th>#</th><th>Statement</th><th>Due date</th><th class="num">TAD</th>
        <th class="num">MAD</th><th class="num">Paid</th><th>Status</th></tr></thead>
      <tbody>${bills.map((b) => `
        <tr class="row-link" data-drill-kind="bill" data-drill-id="${esc(b.bill_id)}">
          <td class="mono">#${esc(String(b.number ?? b.bill_number))}</td>
          <td>${shortDate(b.statement_date)}</td>
          <td>${shortDate(b.payment_due_date)}</td>
          <td class="num">${money(b.total_amount_due_paise)}</td>
          <td class="num">${money(b.minimum_amount_due_paise)}</td>
          <td class="num">${money(b.amount_paid_paise)}</td>
          <td>${badge(b.bill_status)}</td></tr>`).join("")
        || `<tr><td colspan="7" class="muted">No statements yet.</td></tr>`}</tbody>
    </table></div></div>`;
}

/* loans */
async function renderLoansTab(panel, c) {
  const data = await api(`${CMS}/accounts/${c.account.account_id}/loans`);
  const loans = data.items || [];
  panel.innerHTML = `<div class="card"><div class="card-head"><h2>Loans</h2>
      <span class="muted mono">${loans.length}</span></div>
    <div class="table-wrap"><table class="data">
      <thead><tr><th>Loan</th><th>Type</th><th class="num">Principal</th>
        <th class="num">EMI</th><th class="num">Outstanding</th><th>Status</th></tr></thead>
      <tbody>${loans.map((l) => `
        <tr class="row-link" data-drill-kind="loan" data-drill-id="${esc(l.loan_id)}">
          <td class="mono">#${esc(String(l.number ?? "—"))}</td>
          <td>${esc(l.loan_type)}</td>
          <td class="num">${money(l.principal_paise)}</td>
          <td class="num">${money(l.emi_amount_paise)}</td>
          <td class="num">${money(l.outstanding_principal_paise)}</td>
          <td>${badge(l.loan_status)}</td></tr>`).join("")
        || `<tr><td colspan="6" class="muted">No loans on this account.</td></tr>`}</tbody>
    </table></div></div>`;
}

/* form factors */
async function renderFormFactorsTab(panel, c) {
  const data = await api(`${CMS}/accounts/${c.account.account_id}/form-factors`);
  state.formFactors = data;
  const cards = data.cards || [];
  const handles = data.upi_handles || [];
  panel.innerHTML = `<div class="card">
    <div class="card-head"><h2>Cards</h2><span class="muted mono">${cards.length}</span></div>
    <div class="table-wrap"><table class="data">
      <thead><tr><th>Card</th><th>Network</th><th>Category</th><th>Expiry</th>
        <th>Status</th><th>UPI</th><th>Controls</th></tr></thead>
      <tbody>${cards.map((card) => `
        <tr>
          <td class="strong mono">•••• ${esc(card.last_four)}</td>
          <td>${esc(card.network)}</td>
          <td>${esc(card.category.replace(/_/g, " "))}</td>
          <td>${shortDate(card.expiry)}</td>
          <td>${badge(card.status)}</td>
          <td>${badge(card.upi_enabled ? "ENABLED" : "OFF", card.upi_enabled ? "ok" : "plain")}</td>
          <td class="mono muted">${(() => {
            const off = Object.entries(card.controls).filter(([, on]) => !on).map(([k]) => k);
            return off.length ? `off: ${off.join(", ")}` : "all channels on";
          })()}</td>
        </tr>`).join("") || `<tr><td colspan="7" class="muted">No cards issued.</td></tr>`}</tbody>
    </table></div>
  </div>
  <div class="card" style="margin-top:16px">
    <div class="card-head"><h2>UPI handles</h2><span class="muted mono">${handles.length}</span></div>
    <div class="table-wrap"><table class="data">
      <thead><tr><th>VPA</th><th>Status</th><th>Linked card</th><th>Device</th><th>Created</th><th></th></tr></thead>
      <tbody>${handles.map((h) => `
        <tr>
          <td class="strong mono">${esc(h.vpa)}</td>
          <td>${badge(h.status, h.status === "ACTIVE" ? "ok" : "bad")}</td>
          <td class="mono">${(() => {
            const linked = cards.find((x) => x.card_id === h.card_id);
            return linked ? `•••• ${esc(linked.last_four)}` : "—";
          })()}</td>
          <td class="muted">${esc(h.device_ref || "—")}</td>
          <td>${shortDateTime(h.created_at)}</td>
          <td>${h.status === "ACTIVE"
            ? `<button class="btn btn-secondary btn-sm" data-upi-block="${esc(h.upi_handle_id)}">Block</button>`
            : `<button class="btn btn-secondary btn-sm" data-upi-unblock="${esc(h.upi_handle_id)}">Unblock</button>`}</td>
        </tr>`).join("") || `<tr><td colspan="6" class="muted">No UPI handles.</td></tr>`}</tbody>
    </table></div>
    <div class="btn-row" style="margin-top:12px">
      <button class="btn btn-sm" data-upi-issue="1">Issue UPI handle</button>
    </div>
  </div>`;
}

/* channels */
async function renderChannelsTab(panel, c) {
  const data = await api(`${CMS}/accounts/${c.account.account_id}/channel-limits`);
  state.channels = data.items || [];
  panel.innerHTML = `<div class="card">
    <div class="card-head"><h2>Channel limits</h2>
      <span class="muted mono">changes go through an NSTP request</span></div>
    <div class="table-wrap"><table class="data">
      <thead><tr><th>Channel</th><th>State</th><th class="num">Per transaction</th>
        <th class="num">Daily</th><th class="num">Used today</th><th class="num">Available</th>
        <th>Action</th></tr></thead>
      <tbody>${state.channels.map((ch) => `
        <tr>
          <td class="strong">${esc(ch.channel)}</td>
          <td>${badge(ch.enabled ? "ENABLED" : "DISABLED", ch.enabled ? "ok" : "bad")}</td>
          <td class="num">${money(ch.per_transaction_paise)}</td>
          <td class="num">${money(ch.daily_paise)}</td>
          <td class="num">${money(ch.daily_used_paise)}</td>
          <td class="num">${money(ch.daily_available_paise)}</td>
          <td><button class="btn btn-secondary btn-sm" data-channel-toggle="${esc(ch.channel)}"
            data-enabled="${ch.enabled ? "false" : "true"}">${ch.enabled ? "Switch off" : "Switch on"}</button></td>
        </tr>`).join("")}</tbody>
    </table></div>
    <div class="hint" style="margin-top:8px">A toggle or a cap change is raised as a request and only lands
      once the owning team approves it, so the maker and the checker are both on the record.</div>
  </div>
  <div class="card" style="margin-top:16px">
    <div class="card-head"><h2>Change a channel cap</h2></div>
    <form data-form="channel-set" class="form-grid">
      <div class="field"><label>Channel</label>
        <select name="channel">${optionList(state.channels.map((x) => ({ id: x.channel, label: x.channel })), "id", (x) => x.label)}</select></div>
      <div class="field"><label>Access</label>
        <select name="enabled"><option value="true">Enabled</option><option value="false">Disabled</option></select></div>
      <div class="field"><label>Per transaction (INR)</label>
        <input name="per_transaction" type="number" step="0.01" value="20000" /></div>
      <div class="field"><label>Daily (INR)</label>
        <input name="daily" type="number" step="0.01" value="50000" /></div>
      <div class="field full"><label>Reason</label><input name="reason" required value="customer request" /></div>
      <div class="full"><button class="btn" type="submit">Raise request</button></div>
    </form>
    <div class="hint">Access and limits change together in one request.</div>
  </div>`;
}

/* requests */
async function renderRequestsTab(panel, c) {
  const [data, teams] = await Promise.all([
    api(`${CRM}/service-requests?account_id=${c.account.account_id}&limit=200`),
    api(`${CMS}/teams`).catch(() => ({ items: [] })),
  ]);
  if (!state.teamNames) {
    state.teamNames = Object.fromEntries((teams.items || []).map((t) => [t.team_id, t.team_code]));
  }
  const rows = data.items || [];
  panel.innerHTML = `<div class="card"><div class="card-head"><h2>Queries, requests and complaints</h2>
      <span class="muted mono">${rows.length}</span></div>
    <div class="table-wrap"><table class="data">
      <thead><tr><th>Type</th><th>Category</th><th>Workflow</th><th>Team</th>
        <th>Status</th><th>Resolution</th><th>Raised</th></tr></thead>
      <tbody>${rows.map((r) => `
        <tr class="row-link" data-drill-kind="request" data-drill-id="${esc(r.service_request_id)}">
          <td class="strong">${esc(r.subject || r.type)}<br><span class="muted mono">#${esc(String(r.number ?? "—"))}</span></td>
          <td>${esc(r.category)}</td>
          <td>${badge(r.workflow_type || "—", r.workflow_type === "STP" ? "ok" : "warn")}</td>
          <td class="mono">${esc(state.teamNames?.[r.assigned_team_id] || "—")}</td>
          <td>${badge(r.status)}</td>
          <td>${r.resolution ? badge(r.resolution, r.resolution === "REJECTED" ? "bad" : "ok") : "—"}</td>
          <td>${shortDateTime(r.created_at)}</td></tr>`).join("")
        || `<tr><td colspan="7" class="muted">Nothing raised on this account.</td></tr>`}</tbody>
    </table></div></div>`;
}

/* ---------------- drill-down screens ---------------- */

async function renderDrill(panel, drill) {
  const c = state.context;
  const accountId = c.account.account_id;
  panel.innerHTML = `<div class="card"><p class="hint">Loading…</p></div>`;

  if (drill.kind === "ledger-group") {
    const data = await api(`${CMS}/accounts/${accountId}/ledgers/group/${encodeURIComponent(drill.id)}?limit=300`);
    const book = data.book;
    const entries = data.entries || [];
    state.acctLedger = entries;
    const drSum = entries.reduce((acc, e) => acc + (e.direction === "D" ? (e.transaction_amount_paise || 0) : 0), 0);
    const crSum = entries.reduce((acc, e) => acc + (e.direction === "C" ? (e.transaction_amount_paise || 0) : 0), 0);
    const netDrCr = drSum - crSum;
    panel.innerHTML = `<div class="card" style="margin-bottom:16px">
      ${drillBar(book.label, `${humanize(book.account_class)} · ${entries.length} entries`)}
      <div class="hint" style="margin:8px 0">${esc(book.description || "")}</div>
      <div class="grid grid-3" style="margin-top:10px">
        <div class="list-row"><span class="k">Total Debits</span><span class="v mono">${money(book.debit_total_paise)}</span></div>
        <div class="list-row"><span class="k">Total Credits</span><span class="v mono">${money(book.credit_total_paise)}</span></div>
        <div class="list-row"><span class="k">${book.group_code === "MAIN" ? "Net (Debit - Credit) / Outstanding" : "Balance"}</span>
          <span class="v mono strong">${money(book.balance_paise)}</span></div>
      </div>
    </div>
    <div class="card"><div class="table-wrap table-scroll"><table class="data">
      <thead><tr>
        <th>Transaction ID</th><th>Code</th><th>Type</th><th>Sub-Type</th><th>Ledger</th><th>Dr / Cr</th>
        <th>Txn Currency</th><th class="num">Txn Amount</th>
        <th>Billing Currency</th><th class="num">Billing Amount</th>
        <th class="num">Amount Due</th><th>Book Date</th><th>Value Date</th>
        <th>Bill Status</th><th>Bill ID</th><th>Merchant / Narrative</th>
        <th class="num">Debit</th><th class="num">Credit</th>
      </tr></thead>
      <tbody>${entries.map((e) => {
        const displayDue = e.direction === "C" ? 0 : Math.max(0, e.due_amount_paise || 0);
        const narr = e.merchant_name || e.narrative || "—";
        const subType = typeof txSubType === "function" ? txSubType(e) : humanize(e.transaction_code || e.ledger_code);
        return `
        <tr class="row-link" data-drill-kind="transaction" data-drill-id="${esc(e.entry_id)}">
          <td class="mono strong">${e.number ? `#${esc(String(e.number))}` : "—"}</td>
          <td class="mono strong">${esc(e.numeric_code || "—")}</td>
          <td class="strong">${esc(e.numeric_code_label || humanize(e.transaction_type || e.transaction_code))}</td>
          <td>${esc(subType)}</td>
          <td>${esc(humanize(e.ledger_code))}</td>
          <td><span class="drcr ${esc(e.direction)}">${e.direction === "D" ? "Dr" : "Cr"}</span></td>
          <td class="mono">${esc(e.transaction_currency || "INR")}</td>
          <td class="num">${money(e.transaction_amount_paise)}</td>
          <td class="mono">${esc(e.billing_currency || "INR")}</td>
          <td class="num">${money(e.billing_amount_paise)}</td>
          <td class="num strong">${money(displayDue)}</td>
          <td class="muted">${shortDate(e.posted_at)}</td>
          <td>${shortDate(e.value_date || e.transaction_date)}</td>
          <td>${e.is_billed ? badge("BILLED", "ok") : badge("UNBILLED", "warn")}</td>
          <td class="mono">${e.is_billed && e.bill_id ? `<a href="#" class="entity-link" data-stop="1" data-drill-kind="bill" data-drill-id="${esc(e.bill_id)}">#${esc(String(e.bill_number || "—"))}</a>` : "—"}</td>
          <td class="col-narrative" title="${esc(narr)}">${esc(narr)}</td>
          <td class="num">${e.direction === "D" ? money(e.transaction_amount_paise) : "—"}</td>
          <td class="num">${e.direction === "C" ? money(e.transaction_amount_paise) : "—"}</td></tr>`;
      }).join("")
        || `<tr><td colspan="18" class="muted">No entries in this ledger.</td></tr>`}
        ${entries.length ? `<tr style="background:var(--surface-subtle);font-weight:700">
          <td colspan="16">Sum (Debit - Credit) = ${money(netDrCr)}</td>
          <td class="num">${money(drSum)}</td>
          <td class="num">${money(crSum)}</td></tr>` : ""}
      </tbody>
    </table></div></div>`;
    return;
  }

  if (drill.kind === "ledger") {
    const data = await api(`${CMS}/accounts/${accountId}/ledgers/${encodeURIComponent(drill.id)}`);
    state.drillBook = data;
    panel.innerHTML = `<div class="card" style="margin-bottom:16px">
      ${drillBar(`${data.book.ledger_code} ledger`, `${data.book.account_class} · normal ${data.book.normal_side} · ${data.book.entry_count} entries · balance ${money(data.book.balance_paise)}`)}
      <div class="grid grid-3" style="margin-top:12px">
        <div class="list-row"><span class="k">Debits</span><span class="v">${money(data.book.debit_total_paise)}</span></div>
        <div class="list-row"><span class="k">Credits</span><span class="v">${money(data.book.credit_total_paise)}</span></div>
        <div class="list-row"><span class="k">Balance</span><span class="v strong">${money(data.book.balance_paise)}</span></div>
      </div>
      <div class="hint">An individual ledger records what moved through it. Due amount lives on the main ledger.</div>
    </div>
    <div class="card"><div class="table-wrap"><table class="data">
      <thead><tr><th>Value date</th><th>Code</th><th>Type</th><th>D/C</th>
        <th class="num">Amount</th><th>Narrative</th></tr></thead>
      <tbody>${data.entries.map((e) => `
        <tr class="row-link" data-drill-kind="transaction" data-drill-id="${esc(e.entry_id)}">
          <td class="mono">#${esc(String(e.number ?? "—"))}</td>
          <td>${shortDate(e.value_date || e.transaction_date)}</td>
          <td>${esc(humanize(e.transaction_code))}</td>
          <td>${esc(humanize(e.transaction_type))}</td>
          <td>${e.direction === "D" ? "Dr" : "Cr"}</td>
          <td class="num">${money(e.transaction_amount_paise)}</td>
          <td class="muted">${esc(e.narrative || "")}</td></tr>`).join("")
        || `<tr><td colspan="6" class="muted">No entries in this book.</td></tr>`}</tbody>
    </table></div></div>`;
    return;
  }

  if (drill.kind === "main-ledger") {
    const data = await api(`${CMS}/accounts/${accountId}/ledger?limit=300&customer_only=true`);
    const items = data.items || [];
    state.acctLedger = items;
    const due = items.reduce((sum, e) => sum + (e.due_amount_paise || 0), 0);
    panel.innerHTML = `<div class="card">
      ${drillBar("Main ledger", `${items.length} entries · due sums to ${money(due)}`)}
      <div class="hint" style="margin:10px 0">The common ledger is where the customer's balance is derived.
        Individual books show what moved through them; only this one carries the due amount.</div>
      <div class="table-wrap"><table class="data">
        <thead><tr><th>Value date</th><th>Code</th><th>Type</th><th>D/C</th>
          <th class="num">Transaction</th><th class="num">Billing</th><th class="num">Due</th>
          <th>Cycle</th><th>Bill</th></tr></thead>
        <tbody>${items.map((e) => `
          <tr class="row-link" data-drill-kind="transaction" data-drill-id="${esc(e.entry_id)}">
            <td>${shortDate(e.value_date || e.transaction_date)}</td>
            <td class="mono">${esc(e.transaction_code)}</td>
            <td>${esc(e.transaction_type)}</td>
            <td>${e.direction === "D" ? "Dr" : "Cr"}</td>
            <td class="num">${money(e.transaction_amount_paise)}</td>
            <td class="num">${money(e.billing_amount_paise)}</td>
            <td class="num strong">${money(e.due_amount_paise)}</td>
            <td class="mono">${e.billing_cycle_number ? `#${e.billing_cycle_number}` : "—"}</td>
            <td class="mono">${e.bill_number ? `#${e.bill_number}` : "—"}</td></tr>`).join("")
          || `<tr><td colspan="9" class="muted">No postings yet.</td></tr>`}</tbody>
      </table></div></div>`;
    return;
  }

  if (drill.kind === "auth-detail") {
    const a = await api(`${CMS}/authorisations/${encodeURIComponent(drill.id)}`).catch(() =>
      (state.authorisations || []).find((x) => x.authorisation_id === drill.id)
    );
    if (!a) { panel.innerHTML = `<div class="card">${drillBar("Authorisation")}<p class="hint">Authorisation not found.</p></div>`; return; }
    panel.innerHTML = `<div class="card">
      ${drillBar(`Authorisation ${a.number ? `#${a.number}` : ""}`, a.authorisation_id)}
      <div class="btn-row" style="margin-top:8px">${badge(a.status)} ${badge(a.channel, "brand")}</div>
      <div class="grid grid-3" style="margin-top:14px">
        <div class="kv"><span class="k">Authorisation ID</span><span class="v mono">${a.number ? `#${esc(String(a.number))}` : esc(a.authorisation_id)}</span></div>
        <div class="kv"><span class="k">Merchant</span><span class="v">${esc(a.merchant_name || "—")}</span></div>
        <div class="kv"><span class="k">Channel</span><span class="v">${esc(humanize(a.channel))}</span></div>
        <div class="kv"><span class="k">Authorised Amount</span><span class="v mono strong">${money(a.amount_paise)}</span></div>
        <div class="kv"><span class="k">Settled Amount</span><span class="v mono">${money(a.settled_amount_paise)}</span></div>
        <div class="kv"><span class="k">Status</span><span class="v">${esc(humanize(a.status))}</span></div>
        <div class="kv"><span class="k">Authorised At</span><span class="v">${shortDateTime(a.authorised_at)}</span></div>
        <div class="kv"><span class="k">Expires At</span><span class="v">${shortDateTime(a.expires_at)}</span></div>
        <div class="kv"><span class="k">MCC / External Ref</span><span class="v mono">${esc(a.mcc || a.merchant_category_code || "—")} · ${esc(a.external_ref || "—")}</span></div>
      </div>
    </div>`;
    return;
  }

  if (drill.kind === "stl-detail") {
    const s = await api(`${CMS}/settlements/${encodeURIComponent(drill.id)}`).catch(() =>
      (state.settlements || []).find((x) => x.settlement_id === drill.id)
    );
    if (!s) { panel.innerHTML = `<div class="card">${drillBar("Settlement")}<p class="hint">Settlement not found.</p></div>`; return; }
    panel.innerHTML = `<div class="card">
      ${drillBar(`Settlement ${s.number ? `#${s.number}` : ""}`, s.settlement_id)}
      <div class="btn-row" style="margin-top:8px">${badge(s.status)} ${badge(s.settlement_type || "SETTLEMENT", s.settlement_type === "REFUND" ? "ok" : "brand")}</div>
      <div class="grid grid-3" style="margin-top:14px">
        <div class="kv"><span class="k">Settlement ID</span><span class="v mono">${s.number ? `#${esc(String(s.number))}` : esc(s.settlement_id)}</span></div>
        <div class="kv"><span class="k">Merchant</span><span class="v">${esc(s.merchant_name || "—")}</span></div>
        <div class="kv"><span class="k">Channel</span><span class="v">${esc(humanize(s.channel))}</span></div>
        <div class="kv"><span class="k">Settled Amount</span><span class="v mono strong">${money(s.amount_paise)}</span></div>
        <div class="kv"><span class="k">Type</span><span class="v">${esc(humanize(s.settlement_type || "SETTLEMENT"))}</span></div>
        <div class="kv"><span class="k">Status</span><span class="v">${esc(humanize(s.status))}</span></div>
        <div class="kv"><span class="k">Settled At</span><span class="v">${shortDateTime(s.settled_at)}</span></div>
        <div class="kv"><span class="k">Linked Authorisation</span><span class="v mono">${esc(s.authorisation_id || "Direct")}</span></div>
        <div class="kv"><span class="k">Ledger Voucher</span><span class="v mono">${esc(s.voucher_id || "—")}</span></div>
      </div>
    </div>`;
    return;
  }

  if (drill.kind === "transaction") {
    const items = state.acctLedger || state.ledger || [];
    const e = items.find((x) => x.entry_id === drill.id);
    if (!e) { panel.innerHTML = `<div class="card">${drillBar("Transaction")}<p class="hint">Entry not in the loaded page.</p></div>`; return; }
    const rows = [
      ["ID", `#${e.number ?? "—"}`], ["Entry", e.entry_id], ["Voucher", e.voucher_id],
      ["Ledger", `${e.ledger_code} · ${e.ledger_name || ""}`],
      ["Type / code", `${e.transaction_type} / ${e.transaction_code}`],
      ["Direction", e.direction === "D" ? "Debit" : "Credit"],
      ["Transaction amount", `${money(e.transaction_amount_paise)} ${e.transaction_currency || ""}`],
      ["Billing amount", `${money(e.billing_amount_paise)} ${e.billing_currency || ""}`],
      ["Due amount", money(e.due_amount_paise)],
      ["Value date", shortDate(e.value_date)], ["Transaction date", shortDate(e.transaction_date)],
      ["Billing cycle", e.billing_cycle_number ? `#${e.billing_cycle_number}` : "—"],
      ["Bill", e.bill_number ? `#${e.bill_number}` : "—"],
      ["Posted at", shortDateTime(e.posted_at)], ["Narrative", e.narrative || "—"],
    ];
    panel.innerHTML = `<div class="card">
      ${drillBar("Transaction", e.entry_id)}
      <div class="grid grid-2" style="margin-top:12px">${rows.map(([k, v]) => `
        <div class="list-row"><span class="k">${esc(k)}</span><span class="v mono">${esc(String(v))}</span></div>`).join("")}</div>
    </div>`;
    return;
  }

  if (drill.kind === "bill") {
    const [bill, lines] = await Promise.all([
      api(`${CMS}/bills/${drill.id}`),
      api(`${CMS}/bills/${drill.id}/lines`).catch(() => ({ items: [] })),
    ]);
    const due = Math.max(0, bill.total_amount_due_paise);
    const paid = Math.min(bill.amount_paid_paise, due || bill.amount_paid_paise);
    const outstanding = Math.max(0, due - bill.amount_paid_paise);
    const paidPct = due > 0 ? Math.min(100, Math.round((paid * 100) / due)) : 0;
    const components = [
      ["Purchases", bill.purchases_paise],
      ["EMI principal", bill.emi_principal_paise],
      ["Fees", bill.fees_paise],
      ["Interest", bill.interest_paise],
      ["GST", bill.taxes_paise],
    ].filter(([, value]) => value);

    const lineRows = (lines.items || []).map((l) => `
      <tr>
        <td><span class="comp-chip">${esc(humanize(l.component))}</span></td>
        <td class="col-narrative" title="${esc(l.description || "")}">${esc(l.description || "—")}</td>
        <td class="num">${money(l.amount_paise)}</td>
      </tr>`).join("");

    panel.innerHTML = `
      <div class="bill-hero">
        <div class="bill-hero-main">
          <div class="bill-hero-top">
            <div>
              <div class="bill-eyebrow">Statement</div>
              <h2 class="bill-title">Bill #${esc(String(bill.number ?? bill.bill_number))}</h2>
              <div class="bill-dates">
                Statement ${shortDate(bill.statement_date)}
                <span class="dot-sep">·</span>
                Due ${shortDate(bill.payment_due_date)}
                ${bill.billing_cycle_id ? `<span class="dot-sep">·</span> Cycle ${esc(String(bill.billing_cycle_id).slice(-6))}` : ""}
              </div>
            </div>
            <div class="bill-hero-badges">
              ${badge(bill.bill_status)}
              ${bill.is_current ? badge("CURRENT", "brand") : ""}
            </div>
          </div>

          <div class="bill-numbers">
            <div class="bill-number-block">
              <div class="bill-number-label">Total amount due</div>
              <div class="bill-number">${money(bill.total_amount_due_paise)}</div>
            </div>
            <div class="bill-number-block">
              <div class="bill-number-label">Minimum due</div>
              <div class="bill-number-sm">${money(bill.minimum_amount_due_paise)}</div>
            </div>
            <div class="bill-number-block">
              <div class="bill-number-label">Paid</div>
              <div class="bill-number-sm positive">${money(bill.amount_paid_paise)}</div>
            </div>
            <div class="bill-number-block">
              <div class="bill-number-label">Outstanding</div>
              <div class="bill-number-sm ${outstanding ? "due" : "positive"}">${money(outstanding)}</div>
            </div>
          </div>

          <div class="bill-progress" role="progressbar" aria-valuenow="${paidPct}"
               aria-valuemin="0" aria-valuemax="100" aria-label="Share of the bill paid">
            <div class="bill-progress-fill" style="width:${paidPct}%"></div>
          </div>
          <div class="bill-progress-note">${paidPct}% settled${bill.amount_paid_paise > due ? " · overpaid" : ""}</div>
        </div>

        <aside class="bill-hero-side">
          <div class="bill-side-title">How this bill was built</div>
          ${components.length ? components.map(([label, value]) => `
            <div class="bill-side-row"><span>${esc(label)}</span><span class="mono">${money(value)}</span></div>`).join("")
            : `<div class="bill-side-row"><span>No charge components</span><span class="mono">—</span></div>`}
          <div class="bill-side-row bill-side-strong">
            <span>Previous balance</span><span class="mono">${money(bill.previous_balance_paise)}</span>
          </div>
          <div class="bill-side-row">
            <span>Payments and credits</span><span class="mono">${money(bill.payments_credits_paise)}</span>
          </div>
        </aside>
      </div>

      <div class="card bill-lines">
        <div class="card-head">
          <div>
            <h2>Line items</h2>
            <div class="muted" style="font-size:12px">What the statement billed, in order of posting</div>
          </div>
          <span class="muted mono">${(lines.items || []).length} ${(lines.items || []).length === 1 ? "line" : "lines"}</span>
        </div>
        ${(lines.items || []).length ? `<div class="table-wrap"><table class="data bill-table">
          <thead><tr><th>Component</th><th>Description</th><th class="num">Amount</th></tr></thead>
          <tbody>${lineRows}</tbody>
          <tfoot>
            <tr>
              <td colspan="2">Total billed this cycle</td>
              <td class="num">${money(bill.cycle_due_paise)}</td>
            </tr>
            <tr>
              <td colspan="2">Total amount due</td>
              <td class="num strong">${money(bill.total_amount_due_paise)}</td>
            </tr>
          </tfoot>
        </table></div>`
          : `<p class="hint" style="padding:0 18px 16px">No line items were recorded for this statement.</p>`}
        <div class="bill-actions">
          ${bill.statement_pdf_url ? `<a class="btn btn-secondary btn-sm" href="${esc(bill.statement_pdf_url)}" target="_blank" rel="noopener">Statement PDF</a>` : ""}
          <a class="btn btn-secondary btn-sm" href="${CMS}/bills/${esc(bill.bill_id)}/statement-email.html" target="_blank" rel="noopener">Preview email</a>
          ${canFeature("support", "statement_email") ? `<button class="btn btn-secondary btn-sm" data-resend-bill="${esc(bill.bill_id)}">Re-send email</button>` : ""}
          <button class="btn btn-secondary btn-sm" data-drill-back="1">Back to bills</button>
        </div>
      </div>`;
    return;
  }

  if (drill.kind === "loan") {
    const [loan, schedule] = await Promise.all([
      api(`${CMS}/loans/${drill.id}`), api(`${CMS}/loans/${drill.id}/schedule`),
    ]);
    state.drillSchedule = schedule.items || [];
    panel.innerHTML = `<div class="card" style="margin-bottom:16px">
      ${drillBar(`Loan #${loan.number ?? "—"}`, `${humanize(loan.loan_type)} · ${loan.tenure_months} months · ${(loan.roi_bp / 100).toFixed(2)}% APR`)}
      <div class="btn-row" style="margin-top:8px">${badge(loan.loan_status)}</div>
      <div class="grid grid-3" style="margin-top:12px">
        <div class="list-row"><span class="k">Principal</span><span class="v">${money(loan.principal_paise)}</span></div>
        <div class="list-row"><span class="k">EMI</span><span class="v strong">${money(loan.emi_amount_paise)}</span></div>
        <div class="list-row"><span class="k">Outstanding</span><span class="v">${money(loan.outstanding_principal_paise)}</span></div>
        <div class="list-row"><span class="k">Total interest</span><span class="v">${money(loan.total_interest_paise)}</span></div>
        <div class="list-row"><span class="k">Started</span><span class="v">${shortDate(loan.start_date)}</span></div>
        <div class="list-row"><span class="k">First EMI</span><span class="v">${shortDate(loan.first_emi_date)}</span></div>
      </div></div>
      <div class="card"><div class="card-head"><h2>EMI schedule</h2><span class="muted mono">${state.drillSchedule.length}</span></div>
      <div class="table-wrap"><table class="data">
        <thead><tr><th>EMI ID</th><th>Due</th><th class="num">Principal</th><th class="num">Interest</th>
          <th class="num">GST</th><th class="num">Total</th><th>Posting Status</th><th>Payment Status</th></tr></thead>
        <tbody>${state.drillSchedule.map((i) => `
          <tr class="row-link" data-drill-kind="emi" data-drill-id="${esc(String(i.installment_no))}">
            <td class="mono">#${esc(String(i.number ?? i.installment_no))}</td>
            <td>${shortDate(i.due_date)}</td>
            <td class="num">${money(i.principal_paise)}</td><td class="num">${money(i.interest_paise)}</td>
            <td class="num">${money(i.gst_paise)}</td><td class="num strong">${money(i.total_paise)}</td>
            <td>${badge(i.posting_status || i.status)}</td>
            <td>${badge(i.payment_status || "UNPAID")}</td></tr>`).join("")
          || `<tr><td colspan="8" class="muted">No schedule.</td></tr>`}</tbody></table></div></div>`;
    return;
  }

  if (drill.kind === "emi") {
    const installment = (state.drillSchedule || []).find(
      (i) => String(i.installment_no) === String(drill.id));
    if (!installment) { panel.innerHTML = `<div class="card">${drillBar("EMI")}<p class="hint">Instalment not loaded.</p></div>`; return; }
    const rows = [
      ["EMI ID", `#${installment.number ?? installment.installment_no}`],
      ["Instalment", installment.installment_no], ["Due date", shortDate(installment.due_date)],
      ["Principal", money(installment.principal_paise)],
      ["Interest", money(installment.interest_paise)],
      ["GST", money(installment.gst_paise)],
      ["Total", money(installment.total_paise)],
      ["Posting Status", humanize(installment.posting_status || installment.status)],
      ["Payment Status", humanize(installment.payment_status || "UNPAID")],
      ["Paid", money(installment.paid_amount_paise || 0)],
    ];
    panel.innerHTML = `<div class="card">${drillBar(`EMI ${installment.installment_no}`, shortDate(installment.due_date))}
      <div class="grid grid-2" style="margin-top:12px">${rows.map(([k, v]) => `
        <div class="list-row"><span class="k">${esc(k)}</span><span class="v mono">${esc(String(v))}</span></div>`).join("")}</div></div>`;
    return;
  }

  if (drill.kind === "request") {
    const data = await api(`${CRM}/service-requests/${drill.id}`);
    const r = data.request;
    const issueLabel = r.catalogue_name || shortRequestType(r.type);
    const issueCode = r.catalogue_code || r.type || "—";
    const srAlias = r.alias || (r.number ? `SR-${r.number}` : r.service_request_id);
    const acctDisplay = r.account_number ? `#${r.account_number}` : (r.account_id || "—");
    panel.innerHTML = `<div class="card" style="margin-bottom:16px">
      ${drillBar(`${srAlias} · ${issueLabel}`, `${humanize(r.category)} · ${issueCode}`)}
      ${r.catalogue_description ? `<p class="hint" style="margin:6px 0 12px">${esc(r.catalogue_description)}</p>` : ""}
      <div class="grid grid-4" style="gap:10px;margin-top:12px">
        <div class="kv"><span class="k">Service Request</span><span class="v mono strong"><a href="#" class="entity-link" data-open-sr="${esc(r.service_request_id)}">${esc(srAlias)}</a></span></div>
        <div class="kv"><span class="k">Account</span><span class="v mono">${r.account_id ? `<a href="#/support/${esc(r.account_id)}" class="entity-link" data-open-acct="${esc(r.account_id)}">${esc(acctDisplay)}</a>` : esc(acctDisplay)}${r.customer_name ? `<br><span class="muted" style="font-size:11.5px;font-family:var(--sans)">${esc(r.customer_name)}${r.program_name ? ` · <a href="#/programs" class="entity-link" data-open-program="1">${esc(r.program_name)}</a>` : ""}</span>` : ""}</span></div>
        <div class="kv"><span class="k">Specific Issue Type</span><span class="v strong">${esc(issueLabel)}<br><span class="muted mono" style="font-size:11px">${esc(issueCode)}</span></span></div>
        <div class="kv"><span class="k">Category &amp; Workflow</span><span class="v">${badge(humanize(r.category))} ${badge(r.workflow_type || "—", r.workflow_type === "STP" ? "ok" : "warn")}</span></div>
        <div class="kv"><span class="k">Status</span><span class="v">${badge(r.status)}</span></div>
        <div class="kv"><span class="k">Assigned Team</span><span class="v">${esc(humanize(state.teamNames?.[r.assigned_team_id] || "—"))}</span></div>
        <div class="kv"><span class="k">Raised</span><span class="v">${shortDateTime(r.created_at)}</span></div>
        <div class="kv"><span class="k">Remarks / Resolution</span><span class="v">${esc(r.resolution_reason || r.resolution || "—")}</span></div>
      </div>
      ${r.description ? `<div class="kv" style="margin-top:12px"><span class="k">Issue Details / Description</span><span class="v">${esc(r.description)}</span></div>` : ""}
      ${r.parameters && Object.keys(r.parameters).length ? `<div style="margin-top:12px"><details class="unhold-expand" open><summary>Request Parameters</summary><div class="expand-body"><pre class="code-block">${esc(JSON.stringify(r.parameters, null, 2))}</pre></div></details></div>` : ""}
      ${r.response_payload && Object.keys(r.response_payload).length ? `<div style="margin-top:12px"><details class="unhold-expand" open><summary>Execution / Query Result Details</summary><div class="expand-body"><pre class="code-block">${esc(JSON.stringify(r.response_payload, null, 2))}</pre></div></details></div>` : ""}
    </div>
    <div class="card"><div class="card-head"><h2>Timeline &amp; Notes</h2><span class="muted mono">${data.notes.length}</span></div>
      ${data.notes.map((n) => `<div class="list-row"><span class="k">${shortDateTime(n.created_at)} · ${esc(n.author || "system")}</span>
        <span class="v">${esc(n.note)}</span></div>`).join("") || `<p class="hint">No notes.</p>`}</div>`;
    return;
  }

  panel.innerHTML = `<div class="card">${drillBar("Unknown screen")}</div>`;
}

function limitsCard(c) {
  const l = c.limits;
  const rows = [
    ["Total", l.total_paise, "strong"],
    ["Used", l.used_paise, ""],
    ["Open to buy", l.open_to_buy_paise, "strong"],
    ["Cash total", l.cash_total_paise, ""],
    ["Cash used", l.cash_used_paise, ""],
    ["Cash open to buy", l.cash_open_to_buy_paise, "strong"],
    ["Authorisation hold", l.authorisation_hold_paise, ""],
    ["Dispute hold", l.dispute_hold_paise, ""],
    ["Surplus hold", l.surplus_hold_paise, ""],
    ["EMI hold", l.emi_hold_paise, ""],
    ["Surplus", l.surplus_paise, ""],
  ];
  return `<div class="card" style="margin-top:16px">
    <div class="card-head"><h2>Limits &amp; Availability</h2>
      <span class="muted mono">OTB ${money(l.open_to_buy_paise)}</span></div>
    <div class="grid grid-3" style="gap:0 24px">
      ${rows.map(([label, value, cls]) => `
        <div class="list-row"><span class="k">${esc(label)}</span>
        <span class="v ${cls}">${money(value)}</span></div>`).join("")}
    </div>
    <div class="hint" style="margin-top:8px">
      Open to buy = total − used − (authorisation + dispute + surplus + EMI holds).
      Authorisation holds credit; settlement turns it into used; an EMI conversion
      moves used into the EMI hold until instalments post it back.
    </div>
  </div>`;
}

function bucketsCard(c) {
  const buckets = c.bucket_balances || [];
  if (!buckets.length) {
    return `<div class="card" style="margin-top:16px">
      <div class="card-head"><h2>DPD buckets</h2>${badge("CURRENT", "ok")}</div>
      <p class="hint">No overdue balance, so no bucket holds a balance.</p></div>`;
  }
  const totals = buckets.reduce((acc, b) => {
    for (const key of ["principal_paise", "cash_principal_paise", "emi_principal_paise", "emi_interest_paise",
                       "fee_paise", "charge_paise", "gst_paise", "total_paise"]) {
      acc[key] = (acc[key] || 0) + (b[key] || 0);
    }
    return acc;
  }, {});
  return `<div class="card" style="margin-top:16px">
    <div class="card-head"><h2>DPD buckets</h2>
      <span class="muted mono">${buckets.length} bucket${buckets.length > 1 ? "s" : ""} · ${money(totals.total_paise)}</span></div>
    <div class="table-wrap"><table class="data">
      <thead><tr><th>Bucket</th><th class="num">DPD</th><th class="num">Bills</th>
        <th class="num">Principal</th><th class="num">Cash principal</th>
        <th class="num">EMI principal</th>
        <th class="num">EMI interest</th><th class="num">Fees</th>
        <th class="num">Charges</th><th class="num">GST</th><th class="num">Total</th></tr></thead>
      <tbody>
        ${buckets.map((b) => `
          <tr>
            <td class="strong">${esc(b.bucket.replace(/_/g, " "))}</td>
            <td class="num">${b.max_dpd}</td>
            <td class="num">${b.bill_count}</td>
            <td class="num">${money(b.principal_paise)}</td>
            <td class="num">${money(b.cash_principal_paise)}</td>
            <td class="num">${money(b.emi_principal_paise)}</td>
            <td class="num">${money(b.emi_interest_paise)}</td>
            <td class="num">${money(b.fee_paise)}</td>
            <td class="num">${money(b.charge_paise)}</td>
            <td class="num">${money(b.gst_paise)}</td>
            <td class="num strong">${money(b.total_paise)}</td>
          </tr>`).join("")}
        ${buckets.length > 1 ? `<tr>
          <td class="strong">Total</td><td></td><td></td>
          <td class="num strong">${money(totals.principal_paise)}</td>
          <td class="num strong">${money(totals.cash_principal_paise)}</td>
          <td class="num strong">${money(totals.emi_principal_paise)}</td>
          <td class="num strong">${money(totals.emi_interest_paise)}</td>
          <td class="num strong">${money(totals.fee_paise)}</td>
          <td class="num strong">${money(totals.charge_paise)}</td>
          <td class="num strong">${money(totals.gst_paise)}</td>
          <td class="num strong">${money(totals.total_paise)}</td></tr>` : ""}
      </tbody>
    </table></div>
    <div class="hint" style="margin-top:8px">
      Each bill is aged on its own due date, so one account can hold balances in more than one bucket.
      Payments are appropriated tax first, then charges, fees, interest and principal.
    </div>
  </div>`;
}

function apportionmentCard(c) {
  const groups = c.apportionment_groups || [];
  const latest = c.apportionment;
  const rows = groups.length ? groups : (latest ? [{
    repayment_voucher_id: latest.repayment_voucher_id, applied_at: latest.applied_at,
    strategy: latest.strategy, total_paise: latest.total_paise, lines: latest.lines,
  }] : []);
  if (!rows.length) {
    return `<div class="card" style="margin-top:16px">
      <div class="card-head"><h2>Repayment apportionment</h2></div>
      <p class="hint">No repayment has been applied on this account yet.</p></div>`;
  }
  const open = state.openRepayments || {};
  return `<div class="card" style="margin-top:16px">
    <div class="card-head"><h2>Repayment apportionment</h2>
      <span class="muted mono">${rows.length} repayment${rows.length > 1 ? "s" : ""}</span></div>
    <div class="table-wrap"><table class="data">
      <thead><tr><th></th><th>Repayment</th><th>Applied</th><th>Strategy</th>
        <th class="num">Amount</th></tr></thead>
      <tbody>${rows.map((g, index) => {
        const isOpen = Boolean(open[g.repayment_voucher_id]);
        return `<tr class="row-link" data-repayment-toggle="${esc(g.repayment_voucher_id)}">
            <td class="mono">${isOpen ? "−" : "+"}</td>
            <td class="mono strong">${esc(g.repayment_voucher_id.slice(0, 16))}…</td>
            <td>${shortDateTime(g.applied_at)}</td>
            <td class="mono muted">${esc(g.strategy || "")}</td>
            <td class="num strong">${money(g.total_paise)}</td></tr>
          ${isOpen ? `<tr><td></td><td colspan="4" style="padding:0 0 10px 0">
            <table class="data" style="margin:0">
              <thead><tr><th>#</th><th>Component</th><th>Receivable ledger</th>
                <th>Bill</th><th class="num">Amount</th></tr></thead>
              <tbody>${(g.lines || []).map((line, i) => `<tr>
                <td class="mono muted">${i + 1}</td>
                <td class="strong">${esc(humanize(line.component))}</td>
                <td class="mono">${esc(line.ledger_code)}</td>
                <td class="mono">${line.bill_id ? `#${esc(String(line.bill_number ?? line.bill_id.slice(0, 8)))}` : "—"}</td>
                <td class="num">${money(line.amount_paise)}</td></tr>`).join("")
                || `<tr><td colspan="5" class="muted">No lines.</td></tr>`}</tbody>
            </table></td></tr>` : ""}`;
      }).join("")}</tbody>
    </table></div>
    <div class="hint" style="margin-top:8px">Each repayment expands into the components it paid off.
      Payments are appropriated tax first, then charges, fees, interest and principal.</div>
  </div>`;
}

function billsCard(c) {
  return `<div class="card">
    <div class="card-head"><h2>Statements</h2><span class="muted mono">${c.bills.length}</span></div>
    <div class="table-wrap"><table class="data">
      <thead><tr><th>#</th><th>Statement</th><th>Due</th><th class="num">Cycle due</th>
        <th class="num">TAD</th><th class="num">MAD</th><th class="num">Paid</th>
        <th>Status</th><th></th></tr></thead>
      <tbody>${(c.bills || []).map((b) => `
        <tr><td class="mono">${b.bill_number}</td><td>${shortDate(b.statement_date)}</td>
        <td>${shortDate(b.payment_due_date)}</td><td class="num">${money(b.cycle_due_paise)}</td>
        <td class="num">${money(b.total_amount_due_paise)}</td>
        <td class="num">${money(b.minimum_amount_due_paise)}</td>
        <td class="num">${money(b.amount_paid_paise)}</td><td>${badge(b.bill_status)}</td>
        <td>${b.statement_pdf_url ? `<a class="btn btn-quiet btn-sm" href="${esc(b.statement_pdf_url)}" target="_blank" rel="noreferrer">PDF</a>` : ""}</td></tr>`).join("")
        || `<tr><td colspan="9" class="muted">No statements yet.</td></tr>`}</tbody>
    </table></div></div>`;
}

function loansCard(c) {
  return `<div class="card">
    <div class="card-head"><h2>Loans</h2><span class="muted mono">${c.loans.length}</span></div>
    ${c.loans.length ? `<div class="table-wrap"><table class="data">
      <thead><tr><th>Type</th><th class="num">Principal</th><th class="num">EMI</th>
        <th class="num">Outstanding</th><th>Status</th></tr></thead>
      <tbody>${c.loans.map((l) => `
        <tr><td>${esc(l.loan_type)}<br><span class="muted mono">${esc(l.loan_id.slice(0, 12))}…</span></td>
        <td class="num">${money(l.principal_paise)}</td><td class="num">${money(l.emi_amount_paise)}</td>
        <td class="num">${money(l.outstanding_principal_paise)}</td><td>${badge(l.loan_status)}</td></tr>`).join("")}</tbody>
      </table></div>` : `<p class="hint">No loans converted.</p>`}</div>`;
}

function feesCard(c) {
  return `<div class="card">
    <div class="card-head"><h2>Fees and charges</h2><span class="muted mono">${c.fees.length}</span></div>
    ${c.fees.length ? `<div class="table-wrap"><table class="data">
      <thead><tr><th>Fee</th><th class="num">Fee</th><th class="num">CGST</th><th class="num">SGST</th>
        <th class="num">IGST</th><th class="num">Total</th><th>Status</th><th></th></tr></thead>
      <tbody>${c.fees.map((f) => `
        <tr><td><span class="strong">${esc(f.fee_type_name || humanize(f.fee_type))}</span><br><span class="muted">${esc(humanize(f.fee_class))}</span></td>
        <td class="num">${money(f.fee_amount_paise)}</td><td class="num">${money(f.cgst_paise)}</td>
        <td class="num">${money(f.sgst_paise)}</td><td class="num">${money(f.igst_paise)}</td>
        <td class="num">${money(f.total_amount_paise)}</td><td>${badge(f.status)}</td>
        <td>${["POSTED", "PARTIALLY_WAIVED"].includes(f.status) ? `<button class="btn btn-quiet btn-sm" data-action="waive-fee" data-fee="${esc(f.fee_charge_id)}">Waive</button>` : ""}</td></tr>`).join("")}</tbody>
      </table></div>` : `<p class="hint">No fee charges posted.</p>`}</div>`;
}

function restrictionsCard(c) {
  const r = c.restrictions;
  return `<div class="card">
    <div class="card-head"><h2>Effective restrictions</h2>${r.effective ? badge(r.effective.alias, "warn") : badge("NONE", "ok")}</div>
    ${r.applied.length ? `<div class="list">${r.applied.map((a) => `
      <div class="list-row"><span class="k">${esc(humanize(a.alias))} <span class="muted">(${esc(humanize(a.level))})</span></span>
      <span class="v">${badge(a.type, a.type === "PERMANENT" ? "bad" : "warn")}</span></div>`).join("")}</div>
      <div class="hint" style="margin-top:8px">Denied: ${esc(r.restricted_actions.map(humanize).join(", ") || "none")}</div>`
      : `<p class="hint">No block code is active.</p>`}
    <div class="btn-row" style="margin-top:12px">
      <button class="btn btn-secondary btn-sm" data-action="goto-blocks">Manage block codes</button></div>
  </div>`;
}

function instrumentsCard(c) {
  return `<div class="card">
    <div class="card-head"><h2>Instruments</h2><span class="muted mono">${c.cards.length}</span></div>
    ${c.cards.length ? `<div class="list">${c.cards.map((card) => `
      <div class="list-row"><span class="k">${esc(card.network)} •••• ${esc(card.last_four)}</span>
      <span class="v">${badge(card.status)}</span></div>`).join("")}</div>`
      : `<p class="hint">No cards issued.</p>`}</div>`;
}

function requestsCard(c) {
  return `<div class="card">
    <div class="card-head"><h2>Open service requests</h2>
      <button class="btn btn-secondary btn-sm" data-action="new-request">Raise request</button></div>
    ${c.open_service_requests.length ? `<div class="list">${c.open_service_requests.map((r) => `
      <div class="list-row"><span class="k">${esc(r.subject)}<br><span class="muted">${esc(shortRequestType(r.type))}</span></span>
      <span class="v">${badge(r.status)}</span></div>`).join("")}</div>`
      : `<p class="hint">No open requests.</p>`}</div>`;
}

function closuresCard(c) {
  const blockers = c.closure_blockers || [];
  return `<div class="card">
    <div class="card-head"><h2>Closure readiness</h2>${badge(blockers.length ? "BLOCKED" : "READY", blockers.length ? "warn" : "ok")}</div>
    ${blockers.length ? `<div class="list">${blockers.map((b) => `
      <div class="list-row"><span class="k">${esc(b.message)}</span><span class="v" style="font-size:11.5px">${esc(humanize(b.code))}</span></div>`).join("")}</div>`
      : `<p class="hint">All closure preconditions satisfied.</p>`}
  </div>`;
}

/* ---------------- operations ---------------- */

function optionList(items, valueKey, labelFn) {
  return items.map((i) => `<option value="${esc(i[valueKey])}">${esc(labelFn(i))}</option>`).join("");
}

function _legacyRenderOperations() {
  const c = state.context;
  if (!c) return;
  // Billed purchases are still convertible: the statement only fixes the due,
  // it does not settle it.
  const purchases = (state.ledger || []).filter(
    (e) => e.ledger_code === "PRINCIPAL" && e.direction === "D" && e.component === "PURCHASE");
  const activeLoans = (c.loans || []).filter((l) => l.loan_status === "ACTIVE");
  const postedFees = (c.fees || []).filter((f) => f.status === "POSTED");
  const interest = (state.ledger || []).filter(
    (e) => e.ledger_code === "EMI_INTEREST" && e.direction === "C");

  $("#ops-body").innerHTML = `
    <div class="grid grid-2">

      <div class="card">
        <div class="card-head"><h2>Refund a settlement</h2>${badge("POSTS TO LEDGER", "warn")}</div>
        ${refundableSettlements().length ? `<form data-form="refund" class="form-grid">
          <div class="field full"><label>Settled purchase</label>
            <select name="settlement_id">${optionList(refundableSettlements(), "settlement_id",
              (x) => `${money(x.amount_paise)} · ${shortDate(x.settled_at)} · ${x.settlement_id.slice(0, 12)}…`)}</select></div>
          <div class="field"><label>Amount (INR, blank = full)</label>
            <input name="amount" type="number" step="0.01" min="0" /></div>
          <div class="field"><label>Reason</label><input name="reason" required value="customer return" /></div>
          <div class="full"><button class="btn" type="submit">Refund</button></div>
        </form>
        <p class="hint" style="margin-top:10px">A refund is itself a settlement row. It credits principal, and any credit balance becomes surplus.</p>`
        : `<p class="hint">No settled purchases available to refund.</p>`}
      </div>

      <div class="card">
        <div class="card-head"><h2>Refund surplus to customer</h2></div>
        <p class="hint">Surplus is a liability: money held for the customer after overpayment or refunds.</p>
        <div class="list" style="margin:10px 0">
          <div class="list-row"><span class="k">Surplus balance</span>
            <span class="v strong">${money(c.balance.surplus_paise)}</span></div>
        </div>
        ${c.balance.surplus_paise > 0 ? `<form data-form="surplus-payout" class="form-grid">
          <div class="field"><label>Amount (INR)</label>
            <input name="amount" type="number" step="0.01" min="0.01"
                   value="${(c.balance.surplus_paise / 100).toFixed(2)}" required /></div>
          <div class="field"><label>Reason</label><input name="reason" required value="customer request" /></div>
          <div class="full"><button class="btn" type="submit">Pay out surplus</button></div>
        </form>` : `<p class="hint">Nothing to refund.</p>`}
      </div>

      <div class="card">
        <div class="card-head"><h2>Adjust credit limit</h2></div>
        <form data-form="limit" class="form-grid">
          <div class="field full"><label>New allocated limit (INR)</label>
            <input name="amount" type="number" step="0.01" required
                   value="${(c.limits.account_allocated_limit_paise / 100).toFixed(2)}" />
            <span class="hint">Cannot fall below used plus held (${money(c.limits.account_used_limit_paise + c.limits.account_hold_limit_paise)}).</span></div>
          <div class="field full"><label>Reason</label><input name="reason" required /></div>
          <div class="full"><button class="btn" type="submit">Apply limit change</button></div>
        </form>
      </div>

      <div class="card">
        <div class="card-head"><h2>Run billing cycle</h2></div>
        <p class="hint">Pick one of the program's cycle dates.</p>
        ${(state.cycleDates || []).length ? `<form data-form="statement" class="form-grid" style="margin-top:10px">
          <div class="field full"><label>Billing cycle date</label>
            <select name="as_of">${optionList(
              (state.cycleDates || []).filter((c) => c.status !== "BILLED"),
              "date", (c) => `${c.date} · ${c.status}`)}</select></div>
          <div class="full"><button class="btn" type="submit">Generate statement</button></div>
        </form>` : `<p class="hint">No cycle dates are configured for this program.</p>`}
      </div>

      <div class="card">
        <div class="card-head"><h2>Receive repayment</h2></div>
        <form data-form="payment" class="form-grid">
          <div class="field"><label>Amount (INR)</label>
            <input name="amount" type="number" step="0.01" min="0.01" required /></div>
          <div class="field"><label>Channel</label>
            <select name="channel"><option>BBPS</option><option>PG</option><option>NEFT</option><option>COLLECTIONS</option></select></div>
          <div class="full"><button class="btn" type="submit">Post repayment</button></div>
        </form>
        <p class="hint" style="margin-top:10px">Credits the customer credit balance, then allocates to open statements.</p>
      </div>

      <div class="card">
        <div class="card-head"><h2>Charge a fee</h2></div>
        ${state.feePolicies.length ? `<form data-form="fee" class="form-grid">
          <div class="field"><label>Fee policy</label>
            <select name="fee_code">${optionList(state.feePolicies, "fee_code",
              (f) => `${f.fee_name} · ${f.fee_method}`)}</select></div>
          <div class="field"><label>Base amount (INR)</label>
            <input name="base" type="number" step="0.01" min="0" value="0" /></div>
          <div class="full"><button class="btn" type="submit">Post fee</button></div>
        </form>` : `<p class="hint">This program has no fee policies.</p>`}
        <p class="hint" style="margin-top:10px">Fee and CGST/SGST post as separate ledger lines.</p>
      </div>

      <div class="card">
        <div class="card-head"><h2>Waive a fee or charge</h2></div>
        ${postedFees.length ? `<form data-form="waiver" class="form-grid">
          <div class="field full"><label>Fee charge</label>
            <select name="fee_charge_id">${optionList(postedFees, "fee_charge_id",
              (f) => `${f.fee_type} · ${money(f.total_amount_paise)}`)}</select></div>
          <div class="field"><label>Approved by</label><input name="approved_by" value="approver.one" required /></div>
          <div class="field"><label>Approval reference</label><input name="approval_ref" placeholder="APR-2026-0001" /></div>
          <div class="field full"><label>Reason</label><input name="reason" required /></div>
          <div class="full"><button class="btn" type="submit">Log waiver</button></div>
        </form>` : `<p class="hint">No posted fees.</p>`}
      </div>

      <div class="card">
        <div class="card-head"><h2>Waive EMI interest</h2></div>
        ${interest.length ? `<form data-form="interest-waiver" class="form-grid">
          <div class="field full"><label>Interest entry</label>
            <select name="entry_id">${optionList(interest, "entry_id",
              (e) => `${money(e.transaction_amount_paise)} · ${shortDate(e.posted_at)}`)}</select></div>
          <div class="field"><label>Approved by</label><input name="approved_by" value="approver.one" required /></div>
          <div class="field full"><label>Reason</label><input name="reason" required /></div>
          <div class="full"><button class="btn" type="submit">Log waiver</button></div>
        </form>` : `<p class="hint">No posted EMI interest.</p>`}
      </div>

      <div class="card">
        <div class="card-head"><h2>Convert purchases to EMI</h2></div>
        ${purchases.length ? `<form data-form="quote" class="form-grid">
          <div class="field full"><label>Source principal entry</label>
            <select name="entry_id">${optionList(purchases, "entry_id",
              (e) => `${money(e.transaction_amount_paise)} · ${esc(e.narrative || "")}`)}</select></div>
          <div class="field"><label>Tenure (months)</label>
            <input name="tenure" type="number" min="3" max="48" value="9" required /></div>
          <div class="field" style="justify-content:flex-end">
            <button class="btn btn-secondary" type="submit">Get quote</button></div>
        </form><div id="quote-panel">${quotePanel()}</div>`
        : `<p class="hint">No unconverted purchase debits available.</p>`}
      </div>

      <div class="card">
        <div class="card-head"><h2>Foreclose a loan</h2></div>
        ${activeLoans.length ? `<form data-form="foreclosure" class="form-grid">
          <div class="field full"><label>Loan</label>
            <select name="loan_id">${optionList(activeLoans, "loan_id",
              (l) => `${l.loan_type} · ${money(l.outstanding_principal_paise)}`)}</select></div>
          <div class="full"><button class="btn btn-secondary" type="submit">Get foreclosure quote</button></div>
        </form><div id="foreclosure-panel">${foreclosurePanel()}</div>`
        : `<p class="hint">No active loans.</p>`}
      </div>

      <div class="card">
        <div class="card-head"><h2>Account closure</h2></div>
        <p class="hint">Authorised only when every precondition passes.</p>
        <div class="btn-row" style="margin-top:10px">
          <button class="btn btn-secondary" data-action="check-closure">Check preconditions</button>
          <button class="btn btn-danger" data-action="close-account">Close account</button>
        </div>
        <div id="closure-panel" style="margin-top:12px"></div>
      </div>
    </div>`;
}

function refundableSettlements() {
  const refunded = new Set((state.settlements || [])
    .filter((x) => x.settlement_type === "REFUND")
    .map((x) => x.refund_of_settlement_id).filter(Boolean));
  return (state.settlements || []).filter(
    (x) => x.settlement_type === "PURCHASE" && x.status === "POSTED" && !refunded.has(x.settlement_id));
}

function authPanel() {
  const a = state.pendingAuthorisation;
  if (!a) return "";
  return `<div class="notice" style="margin-top:14px">
    <strong>Authorised ${esc(a.authorisation_id)}</strong>
    ${money(a.amount_paise)} held on ${esc(a.channel)} · status ${esc(a.status)}.
    <div class="hint" style="margin-top:4px">No ledger entry exists yet. Settle it to post principal.</div>
    <div class="btn-row" style="margin-top:8px">
      <button class="btn btn-sm" data-action="settle-pending">Settle now</button>
    </div></div>`;
}

function quotePanel() {
  const q = state.pendingQuote;
  if (!q) return "";
  return `<div class="notice" style="margin-top:14px">
      <strong>Quote ${esc(q.quote_id)}</strong>
      ${q.payload.tenure_months} months at ${(q.payload.roi_bp / 100).toFixed(2)}% ·
      EMI ${money(q.payload.emi_amount_paise)} · total ${money(q.payload.total_payable_paise)}
      <div class="hint" style="margin-top:4px">Expires ${shortDateTime(q.expires_at)}.</div>
    </div>
    <form data-form="convert" class="form-grid" style="margin-top:12px">
      <div class="field full"><label>Consent reference</label>
        <input name="consent_ref" required placeholder="VOICE-CONSENT-1042" /></div>
      <div class="full"><button class="btn" type="submit">Execute conversion</button></div>
    </form>`;
}

function foreclosurePanel() {
  const f = state.pendingForeclosure;
  if (!f) return "";
  return `<div class="notice" style="margin-top:14px">
      <strong>Foreclosure ${esc(f.loan_foreclosure_id)}</strong>
      Principal ${money(f.principal_outstanding_paise)} + fee ${money(f.foreclosure_fee_paise)}
      + GST ${money(f.gst_on_fee_paise)} = <strong>${money(f.total_payable_paise)}</strong>
    </div>
    <form data-form="execute-foreclosure" class="form-grid" style="margin-top:12px">
      <div class="field full"><label>Consent reference</label>
        <input name="consent_ref" required /></div>
      <div class="full"><button class="btn" type="submit">Execute foreclosure</button></div>
    </form>`;
}

/* ---------------- block codes (Recently Visited Accounts List -> Account Block Codes Detail) ---------------- */

async function renderBlocks() {
  const body = $("#blocks-body");
  if (!body) return;

  // Detail view for a selected account
  if (state.blocksSelectedAccountId) {
    const accId = state.blocksSelectedAccountId;
    body.innerHTML = `<div class="card"><p class="hint">Loading block codes for account…</p></div>`;
    try {
      const ctx = await api(`${CRM}/accounts/${encodeURIComponent(accId)}/context`);
      const defsData = await api(`${CMS}/block-codes/definitions?program_id=${encodeURIComponent(ctx.account.program_id)}`).catch(() => ({ items: [] }));
      state.blockDefinitions = defsData.items || [];
      state.accountId = accId;
      state.context = ctx;
      const definitions = state.blockDefinitions;
      const restrictions = ctx.restrictions || { applied: [], effective: null };
      const applied = restrictions.applied || [];
      const cards = ctx.cards || [];

      body.innerHTML = `
        <div class="ops-bar" style="margin-bottom:14px">
          <button class="btn btn-secondary btn-sm" type="button" data-blocks-back="1">&#8592; Back to Block Codes</button>
          <div class="btn-row">
            <span class="mono strong">${esc(ctx.customer?.full_name || "")} · #${esc(String(ctx.account?.number || "—"))}</span>
            ${restrictions.effective ? badge(restrictions.effective.alias, "warn") : badge("NO ACTIVE BLOCK", "ok")}
          </div>
        </div>

        <div class="card" style="margin-bottom:16px">
          <div class="card-head"><h2>Active Block Codes on Account</h2>
            <span class="muted mono">${applied.length} active</span></div>
          <div class="table-wrap"><table class="data">
            <thead><tr><th>Code</th><th>Level</th><th>Type</th><th>Event</th><th>Applied</th><th>By</th><th></th></tr></thead>
            <tbody>${applied.length ? applied.map((a) => `
              <tr><td class="strong">${esc(humanize(a.alias))}</td>
              <td>${esc(humanize(a.level))}${a.card_id ? `<br><span class="mono muted">${esc(a.card_id.slice(0, 12))}…</span>` : ""}</td>
              <td>${badge(a.type, a.type === "PERMANENT" ? "bad" : "warn")}</td>
              <td>${esc(humanize(a.entry_event))}</td><td>${shortDateTime(a.entry_timestamp)}</td>
              <td>${esc(a.applier || "—")}</td>
              <td>${a.type === "PERMANENT" ? `<span class="hint">irrevocable</span>`
                : `<button class="btn btn-quiet btn-sm" data-action="remove-block" data-applied="${esc(a.applied_block_code_id)}">Remove</button>`}</td></tr>`).join("")
              : `<tr><td colspan="7" class="muted">No block codes are active on this account.</td></tr>`}</tbody>
          </table></div>
        </div>

        <div class="grid grid-2" style="margin-bottom:16px">
          <div class="card">
            <div class="card-head"><h2>Apply a Block Code</h2></div>
            <form data-form="apply-block" class="form-grid">
              <div class="field full"><label>Code</label>
                <select name="alias">${optionList(
                  definitions.filter((d) => d.status === "ACTIVE")
                    .sort((a, b) => (a.type === b.type ? a.alias.localeCompare(b.alias)
                      : a.type === "TEMPORARY" ? -1 : 1)),
                  "alias", (d) => `${humanize(d.alias)} · ${d.description}`)}</select></div>
              <div class="field"><label>Level</label>
                <input name="level_display" readonly value="${esc((definitions[0] || {}).level || "ACCOUNT")}" /></div>
              <div class="field" id="block-card-field"><label>Card</label>
                <select name="card_id"><option value="">—</option>${optionList(cards, "card_id",
                  (k) => `${k.network} •••• ${k.last_four}`)}</select></div>
              <div class="field full"><label>Reason</label><input name="reason" required /></div>
              <div class="field full"><label style="display:flex;gap:8px;align-items:center;text-transform:none;letter-spacing:0">
                <input type="checkbox" name="allow_permanent" style="width:auto" />
                Elevated: permit a permanent block</label>
                <span class="hint" id="block-permanent-hint">Permanent codes cannot be removed by anyone.</span></div>
              <div class="full"><button class="btn" type="submit">Apply Block</button></div>
            </form>
          </div>
          <div class="card">
            <div class="card-head"><h2>Audit Trail</h2></div>
            <div id="block-history" class="hint">Loading…</div>
          </div>
        </div>`;

      syncBlockForm();
      const aliasSelect = document.querySelector('form[data-form="apply-block"] select[name="alias"]');
      if (aliasSelect) aliasSelect.addEventListener("change", syncBlockForm);
      loadBlockHistory();
    } catch (e) {
      body.innerHTML = `<div class="card"><p class="hint">${esc(e.message)}</p></div>`;
    }
    return;
  }

  // List view: Recently Visited Accounts (falling back to client-wide accounts if none visited yet) with applied block codes
  body.innerHTML = `<div class="card"><p class="hint">Loading accounts &amp; applied block codes…</p></div>`;
  try {
    const [recentData, allData] = await Promise.all([
      api(`${CRM}/recent-accounts`).catch(() => ({ items: [] })),
      api(`${CMS}/admin/accounts`).catch(() => ({ items: [] })),
    ]);
    const recent = recentData.items || [];
    const allAccounts = allData.items || [];
    const sourceList = recent.length ? recent : allAccounts;
    const isRecent = recent.length > 0;

    // Fetch live applied block codes for each account in parallel
    const enriched = await Promise.all(sourceList.map(async (item) => {
      const rest = await api(`${CMS}/accounts/${encodeURIComponent(item.account_id)}/restrictions`).catch(() => ({ applied: [], effective: null }));
      const acctMeta = allAccounts.find((a) => a.account_id === item.account_id);
      return {
        account_id: item.account_id,
        account_number: item.number || item.account_number || acctMeta?.account_number,
        customer_name: item.customer_name || acctMeta?.customer_name || "—",
        program_name: acctMeta?.program_name || item.program_id || "—",
        status: item.status || acctMeta?.account_status || "ACTIVE",
        viewed_at: item.viewed_at || null,
        applied: rest.applied || [],
        effective: rest.effective || null,
      };
    }));

    body.innerHTML = `
      <div class="card">
        <div class="card-head">
          <div>
            <h2>${isRecent ? "Recently Visited Accounts — Applied Block Codes" : "Accounts — Applied Block Codes"}</h2>
            <p class="hint">${isRecent
              ? "Accounts you opened recently, with their block codes."
              : "All accounts, with their block codes."}</p>
          </div>
          <span class="muted mono">${enriched.length} accounts</span>
        </div>
        <div class="table-wrap"><table class="data">
          <thead><tr><th>Account ID</th><th>Customer</th><th>Program</th><th>Status</th>
            <th>Applied Block Codes</th>${isRecent ? "<th>Last Viewed</th>" : ""}</tr></thead>
          <tbody>${enriched.map((a) => `
            <tr class="row-link" data-blocks-account-open="${esc(a.account_id)}">
              <td class="mono strong" style="color:var(--brand)">#${esc(String(a.account_number || "—"))}</td>
              <td class="strong">${esc(a.customer_name)}</td>
              <td>${esc(a.program_name)}</td>
              <td>${badge(a.status)}</td>
              <td>${a.applied.length
                ? a.applied.map((bc) => badge(bc.alias, bc.type === "PERMANENT" ? "bad" : "warn")).join(" ")
                : badge("NONE", "ok")}</td>
              ${isRecent ? `<td class="muted">${shortDateTime(a.viewed_at)}</td>` : ""}
            </tr>`).join("") || `<tr><td colspan="${isRecent ? 6 : 5}" class="muted">No accounts available.</td></tr>`}</tbody>
        </table></div>
      </div>`;
  } catch (e) {
    body.innerHTML = `<div class="card"><p class="hint">${esc(e.message)}</p></div>`;
  }
}

function syncBlockForm() {
  const form = document.querySelector('form[data-form="apply-block"]');
  if (!form) return;
  const definition = (state.blockDefinitions || []).find((d) => d.alias === form.alias.value);
  const level = definition ? definition.level : "ACCOUNT";
  if (form.level_display) form.level_display.value = level;
  const cardField = document.getElementById("block-card-field");
  if (cardField) cardField.style.display = level === "CARD" ? "" : "none";
  const hint = document.getElementById("block-permanent-hint");
  if (hint) hint.textContent = definition && definition.type === "PERMANENT"
    ? "This code is permanent and can never be removed, including by an administrator."
    : "Permanent codes cannot be removed by anyone, including an administrator.";
}

async function loadBlockHistory() {
  try {
    const data = await api(`${CMS}/accounts/${state.accountId}/block-codes`);
    $("#block-history").innerHTML = data.history.length
      ? `<div class="list">${data.history.map((h) => `
        <div class="list-row"><span class="k">${esc(humanize(h.alias))} · ${esc(humanize(h.action))}<br>
        <span class="muted">${esc(h.actor)} · ${shortDateTime(h.occurred_at)}</span></span>
        <span class="v">${esc(h.reason || "")}</span></div>`).join("")}</div>`
      : `<p class="hint">No block code activity.</p>`;
  } catch (e) { $("#block-history").textContent = e.message; }
}

/* ---------------- program block code definitions (simulator dashboard) ---------------- */

async function renderBlockDefs() {
  const body = $("#block-defs-body");
  if (!body) return;
  try {
    const progsData = await api(`${CMS}/programs`).catch(() => ({ items: [] }));
    const programs = progsData.items || [];
    const selectedProg = state.blockDefProgramId || programs[0]?.program_id;
    state.blockDefProgramId = selectedProg;
    if (!selectedProg) {
      body.innerHTML = `<div class="card"><p class="hint">No programs configured.</p></div>`;
      return;
    }
    const defsData = await api(`${CMS}/block-codes/definitions?program_id=${encodeURIComponent(selectedProg)}`).catch(() => ({ items: [] }));
    const defs = defsData.items || [];
    body.innerHTML = `
      <div class="card" style="margin-bottom:16px">
        <div class="card-head">
          <div>
            <h2>Select Program</h2>
            <p class="hint">Block codes and what each one restricts, by program.</p>
          </div>
          <span class="muted mono">${defs.length} block codes</span>
        </div>
        <div class="btn-row">
          ${programs.map((p) => `<button class="pill ${p.program_id === selectedProg ? "is-active" : ""}"
            data-block-def-program="${esc(p.program_id)}">${esc(p.program_name)}</button>`).join("")}
        </div>
      </div>

      <div class="card">
        <div class="card-head"><h2>Block Code Definitions</h2><span class="muted mono">Lower priority number wins</span></div>
        <div class="table-wrap"><table class="data">
          <thead><tr><th>Alias</th><th>Category</th><th>Level</th><th>Type</th>
            <th class="num">Priority</th><th>Status</th><th>Function Matrix</th></tr></thead>
          <tbody>${defs.map((d) => `
            <tr>
              <td><div class="strong">${esc(humanize(d.alias))}</div><div class="muted" style="font-size:11.5px">${esc(d.description || "")}</div></td>
              <td>${esc(humanize(d.category))}</td>
              <td>${esc(humanize(d.level))}</td>
              <td>${badge(d.type, d.type === "PERMANENT" ? "bad" : "warn")}</td>
              <td class="num mono">${d.priority}</td>
              <td>${badge(d.status)}</td>
              <td><details class="unhold-expand"><summary>View Matrix</summary>
                <div class="expand-body"><div class="matrix">
                  ${Object.entries(d.function_matrix || {}).map(([k, v]) => `
                    <div class="matrix-cell ${v ? "" : "is-denied"}"><span>${esc(humanize(k))}</span>
                    <span>${v ? "Allowed" : "Denied"}</span></div>`).join("")}
                </div></div></details></td>
            </tr>`).join("") || `<tr><td colspan="7" class="muted">No block codes configured for this program.</td></tr>`}</tbody>
        </table></div>
      </div>`;
  } catch (e) {
    body.innerHTML = `<div class="card"><p class="hint">${esc(e.message)}</p></div>`;
  }
}

/* ---------------- collections (CRM dashboard: recently viewed delinquent accounts) ---------------- */

async function renderCollections() {
  const body = $("#collections-body");
  if (!body) return;

  if (state.collectionsSelectedAccountId) {
    const accId = state.collectionsSelectedAccountId;
    body.innerHTML = `<div class="card"><p class="hint">Loading delinquency detail…</p></div>`;
    try {
      const ctx = await api(`${CRM}/accounts/${encodeURIComponent(accId)}/context`);
      body.innerHTML = `
        <div class="ops-bar" style="margin-bottom:14px">
          <button class="btn btn-secondary btn-sm" type="button" data-collections-back="1">&#8592; Back to Collections</button>
          <div class="btn-row">
            <span class="mono strong">${esc(ctx.customer?.full_name || "")} · #${esc(String(ctx.account?.number || "—"))}</span>
            ${badge(ctx.account?.account_lifecycle || "ACTIVE")}
            <button class="btn btn-sm" type="button" data-collections-ring-account="${esc(accId)}" title="Ring this customer's Consumer App with an incoming Collections call">&#128222; Test Campaign Call</button>
          </div>
        </div>
        <div id="collections-delinq-panel"></div>`;
      renderDelinquencyTab($("#collections-delinq-panel"), ctx);
    } catch (e) {
      body.innerHTML = `<div class="card"><p class="hint">${esc(e.message)}</p></div>`;
    }
    return;
  }

  body.innerHTML = `<div class="card"><p class="hint">Loading delinquent accounts…</p></div>`;
  try {
    const [recentData, allData] = await Promise.all([
      api(`${CRM}/recent-accounts`).catch(() => ({ items: [] })),
      api(`${CMS}/admin/accounts`).catch(() => ({ items: [] })),
    ]);
    const recent = recentData.items || [];
    const allAccounts = allData.items || [];

    const enrichDelinq = async (list) => Promise.all(list.map(async (item) => {
      const delinq = await api(`${CMS}/accounts/${encodeURIComponent(item.account_id)}/delinquency`).catch(() => null);
      const meta = allAccounts.find((a) => a.account_id === item.account_id);
      return {
        account_id: item.account_id,
        account_number: item.number || item.account_number || meta?.account_number,
        customer_name: item.customer_name || meta?.customer_name || "—",
        program_name: meta?.program_name || item.program_id || "—",
        viewed_at: item.viewed_at || null,
        dpd: delinq?.dpd || 0,
        bucket: delinq?.bucket || "CURRENT",
        overdue_amount_paise: delinq?.overdue_amount_paise || 0,
        status: delinq?.status || "CURRENT",
        npa_flag: Boolean(delinq?.npa_flag || delinq?.status === "NPA"),
      };
    }));

    const recentEnriched = (await enrichDelinq(recent)).filter((a) => a.dpd > 0 || a.overdue_amount_paise > 0);
    let rows = recentEnriched;
    let showingRecent = recentEnriched.length > 0;
    if (!rows.length) {
      rows = (await enrichDelinq(allAccounts)).filter((a) => a.dpd > 0 || a.overdue_amount_paise > 0);
    }

    body.innerHTML = `
      <div class="card">
        <div class="card-head">
          <div>
            <h2>${showingRecent ? "Recently Viewed Delinquent Accounts" : "Delinquent Accounts"}</h2>
            <p class="hint">${showingRecent
              ? "Past-due accounts you opened recently."
              : "All past-due accounts."}</p>
          </div>
          <span class="muted mono">${rows.length} delinquent</span>
        </div>
        <div class="table-wrap"><table class="data">
          <thead><tr><th>Account ID</th><th>Customer</th><th>Program</th><th class="num">DPD</th>
            <th>Ageing Bucket</th><th class="num">Overdue Amount</th><th>Status</th>${showingRecent ? "<th>Last Viewed</th>" : ""}<th>Campaign Call</th></tr></thead>
          <tbody>${rows.map((a) => `
            <tr class="row-link" data-collections-open="${esc(a.account_id)}">
              <td class="mono strong" style="color:var(--brand)">#${esc(String(a.account_number || "—"))}</td>
              <td class="strong">${esc(a.customer_name)}</td>
              <td>${esc(a.program_name)}</td>
              <td class="num mono strong">${a.dpd} DPD</td>
              <td>${badge(a.bucket, a.dpd >= 90 ? "bad" : "warn")}</td>
              <td class="num strong">${money(a.overdue_amount_paise)}</td>
              <td>${badge(a.npa_flag ? "NPA" : a.status, a.npa_flag ? "bad" : "warn")}</td>
              ${showingRecent ? `<td class="muted">${shortDateTime(a.viewed_at)}</td>` : ""}
              <td><button class="btn btn-sm" type="button" data-collections-ring-account="${esc(a.account_id)}" title="Ring customer on Consumer App">&#128222; Test Call</button></td>
            </tr>`).join("") || `<tr><td colspan="${showingRecent ? 9 : 8}" class="muted">No delinquent accounts found.</td></tr>`}</tbody>
        </table></div>
      </div>`;
  } catch (e) {
    body.innerHTML = `<div class="card"><p class="hint">${esc(e.message)}</p></div>`;
  }
}

/* ---------------- programs (simulator dashboard) ---------------- */

async function renderPrograms() {
  const body = $("#programs-body");
  if (!body) return;
  try {
    const [progsData, clientsData, productsData] = await Promise.all([
      api(`${CMS}/programs`).catch(() => ({ items: [] })),
      api(`${CMS}/clients`).catch(() => ({ items: [] })),
      api(`${CMS}/products`).catch(() => ({ items: [] })),
    ]);
    state.programs = progsData.items || [];
    const clients = clientsData.items || [];
    const products = productsData.items || [];
    const canMake = typeof canFeature === "function" ? canFeature("programs", "create_program") : true;
    const canCheck = typeof canFeature === "function" ? canFeature("programs", "activate_program") : true;
    const progTone = (st) => (st === "ACTIVE" ? "ok" : st === "DRAFT" ? "warn" : "plain");

    if (state.creatingProgram) {
      body.innerHTML = `
        <div class="ops-bar" style="margin-bottom:14px">
          <button class="btn btn-secondary btn-sm" type="button" data-program-create-cancel="1">&#8592; Back to Programs</button>
          <span class="muted">Maker Step · Saved as DRAFT until Checker approves</span>
        </div>
        <div class="card">
          <div class="card-head">
            <div>
              <h2>Create New Program</h2>
              <p class="hint">A checker approves the program before it goes live.</p>
            </div>
          </div>
          <form data-form="program-create" class="form-grid">
            <div class="field"><label>Client</label>
              <select name="client_id" required>
                ${clients.map((c) => `<option value="${esc(c.client_id)}">${esc(c.client_name)} (${esc(c.client_code)})</option>`).join("")}
              </select></div>
            <div class="field"><label>Product Type</label>
              <select name="product_id" required>
                ${products.map((pr) => `<option value="${esc(pr.product_id)}">${esc(pr.product_name)} (${esc(pr.product_type)})</option>`).join("")}
              </select></div>
            <div class="field"><label>Programme Code</label><input name="programme_code" required placeholder="e.g. PLAT_CC" /></div>
            <div class="field"><label>Program Name</label><input name="program_name" required placeholder="e.g. Platinum Travel Credit Card" /></div>
            <div class="field"><label>Bill Type</label>
              <select name="default_bill_type">
                <option value="STANDARD_MAD_TAD">Standard MAD + TAD</option>
                <option value="TAD_ONLY">TAD Only</option>
                <option value="STATEMENT_TO_LOAN">Statement to Loan</option>
                <option value="TAD_WITH_LOAN_OPTION">TAD with Loan Option</option>
              </select></div>
            <div class="field"><label>Interest-Free Days</label><input name="interest_free_days" type="number" min="0" value="20" /></div>
            <div class="field"><label>Grace Days</label><input name="grace_days" type="number" min="0" value="3" /></div>
            <div class="field"><label>GST (bp)</label><input name="gst_bp" type="number" min="0" value="1800" /></div>
            <div class="full btn-row">
              <button class="btn" type="submit">Draft New Program</button>
              <button class="btn btn-secondary" type="button" data-program-create-cancel="1">Cancel</button>
            </div>
          </form>
        </div>`;
      if (typeof renderCrumbs === "function") renderCrumbs();
      return;
    }

    if (!state.selectedProgramId) {
      body.innerHTML = `
        <div class="card">
          <div class="card-head">
            <div>
              <h2>Programs</h2>
              <p class="hint">Open a program to see its policies and block codes.</p>
            </div>
            <div class="btn-row">
              <span class="muted mono">${state.programs.length} programs</span>
              ${canMake ? `<button class="btn btn-sm" type="button" data-program-create-open="1">+ New Program</button>` : ""}
            </div>
          </div>
          <div class="table-wrap"><table class="data">
            <thead><tr><th>Program ID</th><th>Program Name</th><th>Code</th><th>Bill Type</th>
              <th>Currency</th><th class="num">Interest-Free Days</th><th class="num">Grace Days</th>
              <th class="num">GST %</th><th>Status</th><th></th></tr></thead>
            <tbody>${state.programs.map((p) => `
              <tr class="row-link" data-program-open="${esc(p.program_id)}">
                <td class="mono strong">#${esc(String(p.number || "—"))}</td>
                <td class="strong" style="color:var(--brand)">${esc(p.program_name)}
                  <div class="muted" style="font-size:11px">Maker: ${esc(p.created_by || "seed")}${p.approved_by ? ` · Checker: ${esc(p.approved_by)}` : ""}</div></td>
                <td class="mono">${esc(p.programme_code)}</td>
                <td>${esc(humanize(p.default_bill_type))}</td>
                <td class="mono">${esc(p.currency)}</td>
                <td class="num">${p.interest_free_days ?? 0}</td>
                <td class="num">${p.grace_days ?? 0}</td>
                <td class="num">${((p.gst_bp || 0) / 100).toFixed(2)}%</td>
                <td>${badge(p.status, progTone(p.status))}</td>
                <td>${p.status === "DRAFT" && canCheck
                  ? `<button class="btn btn-secondary btn-sm" type="button" data-activate-program="${esc(p.program_id)}">Approve &amp; Activate</button>`
                  : ""}</td>
              </tr>`).join("") || `<tr><td colspan="10" class="muted">No programs configured.</td></tr>`}</tbody>
          </table></div>
        </div>`;
      if (typeof renderCrumbs === "function") renderCrumbs();
      return;
    }

    const pid = state.selectedProgramId;
    const [progDetail, polData, bcData] = await Promise.all([
      api(`${CMS}/programs/${encodeURIComponent(pid)}`).catch(() => ({})),
      api(`${CMS}/programs/${encodeURIComponent(pid)}/policies`).catch(() => ({ items: [] })),
      api(`${CMS}/block-codes/definitions?program_id=${encodeURIComponent(pid)}`).catch(() => ({ items: [] })),
    ]);
    const p = progDetail.program || state.programs.find((x) => x.program_id === pid);
    const policies = polData.items || [];
    const blocks = bcData.items || [];
    state.policies = policies;
    state.policyProgram = pid;

    body.innerHTML = `
      <div class="ops-bar" style="margin-bottom:14px">
        <button class="btn btn-secondary btn-sm" type="button" data-program-back="1">&#8592; Back to Programs</button>
        ${p ? badge(p.status) : ""}
      </div>
      ${p ? `
      <div class="card" style="margin-bottom:16px">
        <div class="card-head">
          <div>
            <h2>${esc(p.program_name)}</h2>
            <p class="hint">Program configuration and default billing rules.</p>
          </div>
          <span class="mono strong">#${esc(String(p.number || "—"))}</span>
        </div>
        <div class="grid grid-4" style="margin-top:8px">
          <div class="kv"><span class="k">Programme Code</span><span class="v mono">${esc(p.programme_code)}</span></div>
          <div class="kv"><span class="k">Default Bill Type</span><span class="v">${esc(humanize(p.default_bill_type))}</span></div>
          <div class="kv"><span class="k">Currency</span><span class="v mono">${esc(p.currency)}</span></div>
          <div class="kv"><span class="k">GST Rate</span><span class="v mono">${((p.gst_bp || 0) / 100).toFixed(2)}%</span></div>
          <div class="kv"><span class="k">Interest-Free Days</span><span class="v mono">${p.interest_free_days ?? 0} days</span></div>
          <div class="kv"><span class="k">Grace Period</span><span class="v mono">${p.grace_days ?? 0} days</span></div>
          <div class="kv"><span class="k">Status</span><span class="v">${esc(humanize(p.status))}</span></div>
          <div class="kv"><span class="k">Program Ref</span><span class="v mono">${esc(p.program_id)}</span></div>
        </div>
      </div>` : ""}

      <div class="card" style="margin-bottom:16px">
        <div class="card-head">
          <h2>Attached Policies</h2>
          <span class="muted mono">${policies.length} policies</span>
        </div>
        <div class="table-wrap"><table class="data">
          <thead><tr><th>Policy ID</th><th>Policy Name</th><th>Code</th><th>Category</th><th class="num">Version</th><th>Status</th></tr></thead>
          <tbody>${policies.map((pol) => `
            <tr class="row-link" data-policy-open="${esc(pol.policy_id)}" data-policy-from-program="${esc(pid)}">
              <td class="mono">#${esc(String(pol.number || "—"))}</td>
              <td class="strong" style="color:var(--brand)">${esc(pol.policy_name || humanize(pol.policy_code))}</td>
              <td class="mono">${esc(humanize(pol.policy_code))}</td>
              <td>${esc(humanize(pol.policy_category))}</td>
              <td class="num mono">v${pol.version}</td>
              <td>${badge(pol.status)}</td>
            </tr>`).join("") || `<tr><td colspan="6" class="muted">No policies attached.</td></tr>`}</tbody>
        </table></div>
      </div>

      <div class="card">
        <div class="card-head">
          <h2>Program Block Codes</h2>
          <span class="muted mono">${blocks.length} codes</span>
        </div>
        <div class="table-wrap"><table class="data">
          <thead><tr><th>Alias</th><th>Category</th><th>Level</th><th>Type</th><th class="num">Priority</th><th>Description</th></tr></thead>
          <tbody>${blocks.map((b) => `
            <tr>
              <td class="strong">${esc(humanize(b.alias))}</td>
              <td>${esc(humanize(b.category))}</td>
              <td>${esc(humanize(b.level))}</td>
              <td>${badge(b.type, b.type === "PERMANENT" ? "bad" : "warn")}</td>
              <td class="num">${b.priority}</td>
              <td class="muted">${esc(b.description || "—")}</td>
            </tr>`).join("") || `<tr><td colspan="6" class="muted">No block codes configured.</td></tr>`}</tbody>
        </table></div>
      </div>`;
  } catch (e) {
    body.innerHTML = `<div class="card"><p class="hint">${esc(e.message)}</p></div>`;
  }
}

/* ---------------- policies ---------------- */

const POLICY_PARAM_DESC = {
  fee_type: "Which fee definition this policy configures (joining fee, late payment, FX markup, and so on).",
  fee_method: "How the amount is derived: a flat amount, a percentage of a base, or a slab lookup.",
  gst_bp: "GST applied on top of this charge, in basis points (1800 = 18%).",
  flat_amount_paise: "Fixed flat fee amount charged whenever this fee triggers.",
  percentage_bp: "Percentage rate applied to the base amount (in basis points; 100 bp = 1%).",
  cap_paise: "Maximum ceiling amount that can be charged for this percentage-based fee.",
  apr_bp: "Annual Percentage Rate charged on revolving or financed balances.",
  apr_basis: "Basis on which the interest rate is quoted (e.g. Annual / Monthly).",
  roi_bp: "Default annual Rate of Interest applied when converting spend to EMI.",
  fee_class: "Accounting classification of this levy (Fee vs. Charge).",
  slabs: "Tiered fee schedule where the charge depends on the outstanding or base amount slab.",
  min_tenure_months: "Shortest EMI tenure (in months) permitted under this loan policy.",
  max_tenure_months: "Longest EMI tenure (in months) permitted under this loan policy.",
  min_amount_paise: "Minimum transaction or principal amount eligible for EMI conversion.",
  max_amount_paise: "Maximum principal amount allowed for a single EMI loan.",
  day_count: "Day-count convention used to accrue daily interest (e.g. Actual/365).",
  foreclosable: "Whether the customer is permitted to foreclose the loan early.",
  cancellable: "Whether the loan can be cancelled within the free-look cancellation window.",
  tenures: "Approved EMI tenures and their corresponding annual interest rates (APR).",
  processing_fee_code: "Fee policy code triggered automatically when a loan is booked.",
  fee_code: "Associated fee policy code levied when this lifecycle action executes.",
  min_seasoning_days: "Minimum days a loan must remain open before foreclosure is permitted.",
  window_days: "Number of days from loan start within which free-look cancellation is allowed.",
  minimum_due: "Formula controlling how Minimum Amount Due (MAD) is calculated on statements.",
  percentage_of_tad_bp: "Percentage of Total Amount Due used to compute Minimum Amount Due.",
  max_percentage_of_tad_bp: "Upper cap on Minimum Amount Due as a percentage of Total Amount Due.",
  floor_paise: "Minimum floor amount for MAD when TAD exceeds the floor.",
  conditions: "Eligibility rule predicates that must evaluate true for this policy to allow execution.",
  max_amount_paise_waiver: "Maximum single-request waiver amount permitted under this policy.",
  apply_map: "Delinquency DPD thresholds that automatically trigger progressive block codes.",
  strategy: "Order of repayment apportionment across billed components.",
  cycle_dates: "Configured monthly statement dates on the program's billing calendar.",
  service_request_code: "Service request type governed by this permissible policy.",
  attached_fee_policy_code: "Specific individual fee or charge policy to which this waiver permissible policy is attached.",
  is_numeric: "Whether this policy evaluates a requested monetary amount against configurable approval slabs.",
  numeric_metric: "Numeric parameter from the request evaluated against the configured slabs.",
  gating_criteria: "Mandatory eligibility gates evaluated against live account state before permitting or routing the request.",
  disallow_current_delinquency: "Blocks the request if the account is currently delinquent (DPD > 0).",
  min_cycle_txn_count: "Minimum number of posted spend transactions required in the current billing cycle.",
  min_cycle_txn_value_paise: "Minimum total spend value required in the current billing cycle.",
  max_historic_dpd: "Maximum historical Days Past Due (DPD) ever tolerated on the account.",
  disallow_restrictive_block_code: "Blocks the request if any active block code restricts account or card functions.",
  allowed_block_codes: "Non-blocking or whitelisted block code aliases exempt from the restrictive block code gate.",
  default_action: "Resolution path for non-numeric policies once gating criteria pass (Auto-Resolve vs. Require Approval).",
  default_approval_team: "Operations team assigned to review and approve non-numeric requests.",
  approval_team: "Operations team required to approve requests falling within this numeric slab.",
  action: "Automated routing outcome for this slab (Auto-Resolve STP, Require Approval NSTP, or Deny).",
  campaign_type: "Outbound campaign type: Pre-Due Payment Reminder or Delinquency Collections & OTS.",
  days_before_due: "Days before payment due date on which the outbound reminder agent calls the customer.",
  target_buckets: "Delinquency DPD buckets targeted by the outbound collections agent.",
  ots_eligible_buckets: "Delinquency buckets eligible for policy-gated One-Time Settlement (OTS) negotiation.",
  ots_min_dpd: "Minimum Days Past Due required before the agent may offer an OTS settlement.",
  bucket_playbooks: "Bucket-wise conversation and recovery instructions injected into the collections agent.",
  calling_window_ist: "Permitted RBI/TRAI outbound calling hours (IST).",
  policy_setup_type: "Whether this policy is a Deterministic Policy (rules/slabs) or a Support Policy (agent instructions).",
  applies_to_category: "Catalogue category this Support Policy governs (Request, Complaint, or Query).",
  catalogue_code: "Specific request/complaint type governed by this Support Policy, or '*' for the base policy across all items in that category.",
  agent_instructions: "Plain-English instructions the agent refers to while interacting with the customer and logging this request.",
  allow_all_complaints: "When enabled, the Complaint Agent accepts and logs any type of customer complaint into the system.",
  require_policy_lookup: "Whether the Query Agent must perform a policy lookup before answering queries (disabled by default).",
};

function describePolicyParam(key) {
  if (POLICY_PARAM_DESC[key]) return POLICY_PARAM_DESC[key];
  if (key.endsWith("_paise")) return `Monetary threshold or amount for ${humanize(key.replace(/_paise$/, ""))}.`;
  if (key.endsWith("_bp")) return `Rate in basis points for ${humanize(key.replace(/_bp$/, ""))}.`;
  if (key.endsWith("_days")) return `Duration in calendar days for ${humanize(key.replace(/_days$/, ""))}.`;
  if (key.endsWith("_months")) return `Duration in months for ${humanize(key.replace(/_months$/, ""))}.`;
  return `Configured parameter governing ${humanize(key).toLowerCase()}.`;
}

function formatPolicyParam(key, val) {
  if (val === null || val === undefined) return `<span class="muted">None / Unbounded</span>`;
  if (typeof val === "boolean") return badge(val ? "ENABLED" : "DISABLED", val ? "ok" : "plain");
  if (typeof val === "number") {
    if (key.endsWith("_paise")) return `<span class="mono strong">${money(val)}</span>`;
    if (key.endsWith("_bp")) return `<span class="mono strong">${(val / 100).toFixed(2)}%</span> <span class="muted mono">(${val} bp)</span>`;
    if (key.endsWith("_days")) return `<span class="mono strong">${val} days</span>`;
    if (key.endsWith("_months")) return `<span class="mono strong">${val} months</span>`;
    return `<span class="mono strong">${esc(String(val))}</span>`;
  }
  if (typeof val === "string") return `<span class="mono strong">${esc(humanize(val))}</span>`;
  if (Array.isArray(val)) {
    if (!val.length) return `<span class="muted">Empty list</span>`;
    if (typeof val[0] === "object" && val[0] !== null) {
      const cols = Object.keys(val[0]);
      return `<div class="table-wrap" style="margin-top:4px"><table class="data">
        <thead><tr>${cols.map((c) => `<th>${esc(humanize(c.replace(/_paise$|_bp$/, "")))}</th>`).join("")}</tr></thead>
        <tbody>${val.map((row) => `<tr>${cols.map((c) => `<td>${formatPolicyParam(c, row[c])}</td>`).join("")}</tr>`).join("")}</tbody>
      </table></div>`;
    }
    return val.map((x) => `<span class="badge" style="margin:2px">${esc(humanize(String(x)))}</span>`).join(" ");
  }
  if (typeof val === "object") {
    if (Array.isArray(val.all) || Array.isArray(val.any)) {
      const mode = Array.isArray(val.all) ? "All must match" : "Any must match";
      const list = val.all || val.any;
      return `<div class="muted" style="font-size:11px;margin-bottom:4px">${mode}</div>` + formatPolicyParam("conditions", list);
    }
    return `<div class="grid grid-2" style="gap:8px;margin-top:4px">${Object.entries(val).map(([ck, cv]) =>
      `<div class="kv"><span class="k">${esc(humanize(ck.replace(/_paise$|_bp$/, "")))}</span><span class="v">${formatPolicyParam(ck, cv)}</span></div>`
    ).join("")}</div>`;
  }
  return esc(String(val));
}

function policyProgramSearchCard(selectedProg, policyCount) {
  const curLabel = selectedProg ? `${selectedProg.program_name} (#${selectedProg.number || "—"})` : "All Programs";
  const setupFilter = state.policyFilterSetup || "";
  const catFilter = state.policyFilterCategory || "";
  const categories = [
    "FEE", "LOAN", "BILL", "BILLING_CYCLE", "REWARDS", "REPAYMENT", "DELINQUENCY",
    "SUPPORT", "WAIVER", "FORECLOSURE", "CANCELLATION",
  ];
  return `
    <div class="card" style="margin-bottom:16px">
      <div class="card-head">
        <div>
          <h2>Policy Filters</h2>
        </div>
        <span class="muted mono">${policyCount} policies</span>
      </div>
      <div class="grid grid-3" style="gap:12px">
        <div class="field">
          <label>Program</label>
          <div class="dropdown" style="display:block;width:100%">
            <input id="policy-program-search" class="search-input" type="search"
              value="${esc(curLabel)}" style="width:100%"
              placeholder="Search program by name, code, or #Program ID…" autocomplete="off" />
            <div id="policy-program-results" class="dropdown-menu" style="left:0;right:0;width:100%;max-height:260px;overflow:auto" hidden></div>
          </div>
        </div>
        <div class="field">
          <label>Policy Setup Type</label>
          <select id="policy-filter-setup" disabled>
            <option value="DETERMINISTIC" selected>Deterministic Policy (Configure)</option>
          </select>
        </div>
        <div class="field">
          <label>Policy Category</label>
          <select id="policy-filter-category">
            <option value="" ${!catFilter ? "selected" : ""}>All Categories</option>
            ${categories.map((c) => `<option value="${c}" ${catFilter === c ? "selected" : ""}>${esc(humanize(c))}</option>`).join("")}
          </select>
        </div>
      </div>
      ${selectedProg ? `<div class="hint" style="margin-top:10px;display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px">
        <span>Active: <strong>${esc(selectedProg.program_name)}</strong> · #${esc(String(selectedProg.number || "—"))}
        · ${esc(selectedProg.programme_code || "")} · ${selectedProg.interest_free_days ?? 0} interest-free days · GST ${((selectedProg.gst_bp || 0) / 100).toFixed(2)}%</span>
        <button class="btn btn-secondary btn-sm" type="button" data-policy-program="">Show All Programs</button>
      </div>` : `<div class="hint" style="margin-top:10px">Showing policies across <strong>All Programs</strong>.</div>`}
    </div>`;
}

async function renderPolicies() {
  const body = $("#policies-body");
  if (!body) return;
  const [programs, catResp] = await Promise.all([
    api(`${CMS}/programs`).catch(() => ({ items: [] })),
    api(`${CMS}/catalogue`).catch(() => ({ items: [] })),
  ]);
  state.programs = programs.items || [];
  const catalogueItems = catResp.items || [];
  if (state.policyProgram === undefined) {
    state.policyProgram = state.programs[0]?.program_id || "";
  }
  const selected = state.policyProgram || "";

  const qs = new URLSearchParams();
  qs.set("ui_only", "true");
  qs.set("policy_setup_type", "DETERMINISTIC");
  if (selected) qs.set("program_id", selected);
  if (state.policyFilterCategory) qs.set("category", state.policyFilterCategory);

  const data = await api(`${CMS}/policies?${qs.toString()}`).catch(() => ({ items: [] }));
  state.policies = data.items || [];
  const selectedProgObj = selected ? state.programs.find((p) => p.program_id === selected) : null;
  const statusTone = (s) => (s === "ACTIVE" ? "ok" : s === "DRAFT" ? "warn" : "plain");
  const canMakePolicy = typeof canFeature === "function" ? canFeature("policies", "create_policy") : true;
  const canCheckPolicy = typeof canFeature === "function" ? canFeature("policies", "activate_policy") : true;

  // Policy Detail view
  if (state.selectedPolicyId) {
    const pol = state.policies.find((x) => x.policy_id === state.selectedPolicyId);
    if (pol) {
      const ruleEntries = Object.entries(pol.rules || {});
      const setupType = pol.policy_setup_type
        || (pol.policy_category === "SUPPORT" ? "SUPPORT" : "DETERMINISTIC");
      const isNonDet = setupType === "NON_DETERMINISTIC" || setupType === "SUPPORT"
        || ["SUPPORT", "WAIVER", "FORECLOSURE", "CANCELLATION"].includes(pol.policy_category);
      const setupTone = isNonDet ? "muted" : "brand";
      const statusTone = pol.status === "ACTIVE" ? "ok" : pol.status === "DRAFT" ? "brand" : "muted";
      const programName = pol.program_name || selectedProgObj?.program_name || "—";

      // Version chain: what this version replaces, from the same code in view.
      const siblings = state.policies
        .filter((x) => x.policy_code === pol.policy_code && x.program_id === pol.program_id)
        .sort((a, b) => (b.version || 0) - (a.version || 0));
      const supersedes = siblings.find((x) => (x.version || 0) === (pol.version || 0) - 1);

      const kpis = [
        ["Version", `v${pol.version}`, siblings.length > 1 ? `${siblings.length} versions on this program` : "First version", ""],
        ["Status", humanize(pol.status), pol.status === "ACTIVE" ? "Live for the program" : pol.status === "DRAFT" ? "Not live until activated" : "No longer live", "small"],
        ["Effective from", pol.effective_from ? shortDate(pol.effective_from) : "—",
         pol.effective_to ? `Until ${shortDate(pol.effective_to)}` : "Open-ended", "small"],
        ["Parameters", String(ruleEntries.length), isNonDet ? "Instructions and conditions" : "Deterministic rule values", ""],
      ];

      body.innerHTML = `
        <article class="policy-detail">
          <div class="policy-back">
            <button class="btn btn-secondary btn-sm" type="button" data-policy-back="1">&#8592; All policies</button>
            <span class="muted mono">Policy #${esc(String(pol.number || "—"))}</span>
          </div>

          <header class="policy-hero">
            <div>
              <div class="policy-eyebrow">${esc(humanize(pol.policy_category))} policy</div>
              <h1 class="policy-title">${esc(pol.policy_name || humanize(pol.policy_code))}</h1>
              ${pol.description ? `<p class="policy-sub">${esc(pol.description)}</p>` : ""}
              <div class="policy-meta-line">
                <span>Program <strong>${esc(programName)}</strong></span>
                <span>Code <code>${esc(pol.policy_code)}</code></span>
                <span>Version <strong>v${esc(String(pol.version))}</strong></span>
              </div>
              <div class="policy-badges">
                ${badge(pol.status, statusTone)}
                ${badge(isNonDet ? "NON-DETERMINISTIC" : "DETERMINISTIC", setupTone)}
              </div>
            </div>
            <div class="policy-hero-actions">
              ${pol.status === "DRAFT" && canCheckPolicy
                ? `<button class="btn btn-sm" data-activate-policy="${esc(pol.policy_id)}">Activate policy</button>`
                : ""}
              ${canMakePolicy
                ? `<button class="btn btn-secondary btn-sm" type="button" data-policy-copy="${esc(pol.policy_id)}">Copy as new version</button>`
                : ""}
            </div>
          </header>

          <section class="policy-kpis" aria-label="Policy summary">
            ${kpis.map(([label, value, note, cls]) => `
              <div class="policy-kpi">
                <div class="k">${esc(label)}</div>
                <div class="v ${cls}">${esc(value)}</div>
                <div class="n">${esc(note)}</div>
              </div>`).join("")}
          </section>

          <div class="policy-grid">
            <section class="card policy-params">
              <div class="card-head">
                <div>
                  <h2>${isNonDet ? "Instructions and conditions" : "Rule parameters"}</h2>
                  <p class="hint">${isNonDet
                    ? "Plain-English guidance the agent follows when handling this request or complaint."
                    : "Each value below is deterministic: the engine reads it directly, with no model in the loop."}</p>
                </div>
                <span class="muted mono">${ruleEntries.length} parameters</span>
              </div>
              ${ruleEntries.length ? `<div class="policy-param-list">
                ${ruleEntries.map(([key, value]) => `
                  <div class="policy-param">
                    <div>
                      <div class="policy-param-name">${esc(humanize(key.replace(/_paise$|_bp$/, "")))}</div>
                      <div class="policy-param-key">${esc(key)}</div>
                      <div class="policy-param-desc">${esc(describePolicyParam(key))}</div>
                    </div>
                    <div class="policy-param-value">${key === "agent_instructions"
                      ? `<div style="text-align:left;white-space:pre-wrap;font-family:var(--sans);line-height:1.55">${esc(String(value))}</div>`
                      : formatPolicyParam(key, value)}</div>
                  </div>`).join("")}
              </div>
              <div class="policy-param-note">Values are immutable once attached. A change is a new version,
                created fresh against the program, so the history of what was live on any date is preserved.</div>`
                : `<p class="hint" style="padding:0 18px 16px">No rule parameters are configured.</p>`}
            </section>

            <aside class="card policy-identity">
              <div class="card-head"><div><h2>Identity</h2>
                <p class="hint">Where this version sits in the program's policy set.</p></div></div>
              <div class="policy-identity-row"><span class="k">Program</span><span class="v">${esc(programName)}</span></div>
              <div class="policy-identity-row"><span class="k">Category</span><span class="v">${esc(humanize(pol.policy_category))}</span></div>
              <div class="policy-identity-row"><span class="k">Setup type</span><span class="v">${esc(humanize(setupType))}</span></div>
              <div class="policy-identity-row"><span class="k">Policy code</span><span class="v">${esc(pol.policy_code)}</span></div>
              <div class="policy-identity-row"><span class="k">Version</span><span class="v">v${esc(String(pol.version))}</span></div>
              <div class="policy-identity-row"><span class="k">Effective from</span><span class="v">${pol.effective_from ? shortDate(pol.effective_from) : "—"}</span></div>
              <div class="policy-identity-row"><span class="k">Effective to</span><span class="v">${pol.effective_to ? shortDate(pol.effective_to) : "Open-ended"}</span></div>
              <div class="policy-identity-row"><span class="k">Supersedes</span><span class="v">${supersedes ? `v${supersedes.version}` : "Nothing"}</span></div>
              <div class="policy-identity-row"><span class="k">Created by</span><span class="v">${esc(pol.created_by || "—")}</span></div>
              <div class="policy-identity-row"><span class="k">Approved by</span><span class="v">${esc(pol.approved_by || "—")}</span></div>
              <div class="policy-identity-note">A policy is never edited in place. Attaching a new version
                leaves this one intact and unchanged.</div>
            </aside>
          </div>

          <details class="policy-raw">
            <summary>Raw JSON rule definition</summary>
            <pre>${esc(JSON.stringify(pol.rules || {}, null, 2))}</pre>
          </details>
        </article>`;
      return;
    }
  }

  // Dedicated New Policy Form Screen
  if (state.creatingPolicy) {
    const draft = state.policyCopyDraft || null;
    const createSetup = (state.policyCreateSetup === "SUPPORT" || state.policyCreateSetup === "NON_DETERMINISTIC")
      ? "NON_DETERMINISTIC"
      : "DETERMINISTIC";
    const createTargetProg = state.policyCreateProgram || selected || state.programs[0]?.program_id || "";
    const [detData, allPolData] = await Promise.all([
      createTargetProg
        ? api(`${CMS}/programs/${encodeURIComponent(createTargetProg)}/policies?policy_setup_type=DETERMINISTIC&ui_only=true`).catch(() => ({ items: [] }))
        : Promise.resolve({ items: [] }),
      api(`${CMS}/policies?ui_only=true`).catch(() => ({ items: [] })),
    ]);
    state.allPoliciesCatalog = allPolData.items || [];
    const allowedDetCats = ["FEE", "LOAN", "BILL", "BILLING_CYCLE", "REWARDS"];
    const detInstances = (detData.items || []).filter((dp) => allowedDetCats.includes(dp.policy_category));
    const todayIso = new Date().toISOString().slice(0, 10);
    const draftRules = draft?.rules || {};

    // Non-deterministic subtype: SUPPORT | COMPLAINTS | QUERIES
    const rawApplies = (state.policyCreateApplies || draftRules.applies_to_category || "SUPPORT").toUpperCase();
    const normApplies = (rawApplies === "REQUEST" || rawApplies === "SUPPORT")
      ? "SUPPORT"
      : ((rawApplies === "COMPLAINT" || rawApplies === "COMPLAINTS") ? "COMPLAINTS" : "QUERIES");
    const catFilterKey = normApplies === "SUPPORT" ? "REQUEST" : (normApplies === "COMPLAINTS" ? "COMPLAINT" : "QUERY");

    // Curated Support issue types (excludes Post Payment, Redeem Reward Points, Send PIN-set link, Download Statement)
    const curatedSupportList = [
      ["LOAN_CONVERSION", "Loan Conversion"],
      ["LOAN_FORECLOSURE", "Loan Foreclosure"],
      ["LOAN_CANCELLATION", "Loan Cancellation"],
      ["CARD_REPLACEMENT", "Card Replacement"],
      ["ADDON_CARD", "Add On Card"],
      ["SUPPLEMENTARY_CARD", "Supplementary Card"],
      ["TEMPORARY_ADDRESS_CHANGE", "Temporary Address Change"],
      ["EMAIL_ADDRESS_CHANGE", "Email Address Change"],
      ["PERMANENT_ADDRESS_CHANGE", "Permanent Address Change"],
      ["ACCOUNT_BLOCK_UNBLOCK", "Account Block and Unblock"],
      ["TEMP_CARD_BLOCK_UNBLOCK", "Temporary Card Block and Unblock"],
      ["PERM_CARD_BLOCK_UNBLOCK", "Permanent Card Block and Unblock"],
      ["CHANNEL_LIMIT_UPDATE", "Channel level control change and limit change"],
      ["DISPUTE_LOGGING", "Dispute Logging"],
      ["FEE_WAIVER", "Fee Waiver"],
      ["INTEREST_WAIVER", "EMI Interest Waiver"],
      ["SURPLUS_WITHDRAWAL", "Surplus Refund"],
      ["ONE_TIME_SETTLEMENT", "One Time Settlement"],
      ["LIMIT_INCREASE", "Credit Limit Increase"],
      ["STATEMENT_RETRIGGER", "Send Statement"],
      ["PAYMENT_LINK", "Payment Link (Collection link sent to customer's registered email address)"],
      ["CARD_UPGRADE", "Upgrade"],
      ["ACCOUNT_CLOSURE", "Close Account"],
      ["BILLING_CYCLE_CHANGE", "Billing Cycle Change"],
      ["REWARDS_ADJUSTMENT", "Rewards Adjustment"],
    ];
    const filteredCatalogue = catalogueItems.filter((e) => (e.category || "").toUpperCase() === catFilterKey);

    const issueOpts = normApplies === "SUPPORT"
      ? curatedSupportList.map(([code, name]) => ({ code, label: `${name} (${code})` }))
      : (normApplies === "QUERIES"
        ? [
            { code: "*", label: "* — All Queries (Direct API Fetch)" },
            ...filteredCatalogue.map((e) => ({ code: e.code, label: `${e.name} (${e.code})` })),
          ]
        : filteredCatalogue.map((e) => ({ code: e.code, label: `${e.name} (${e.code})` })));

    const validIssueCodes = new Set(issueOpts.map((o) => o.code));
    const draftCatCode = (state.policyCreateCatCode && validIssueCodes.has(state.policyCreateCatCode))
      ? state.policyCreateCatCode
      : (validIssueCodes.has(draftRules.catalogue_code) ? draftRules.catalogue_code : (issueOpts[0]?.code || ""));
    const parentPolicyRequiredCodes = new Set([
      "FEE_WAIVER", "INTEREST_WAIVER", "LOAN_CONVERSION", "LOAN_FORECLOSURE", "LOAN_CANCELLATION",
    ]);
    const requiresParentPolicy = parentPolicyRequiredCodes.has(draftCatCode);
    const draftDetId = draftRules.tagged_deterministic_policy_id
      || detInstances.find((d) => d.policy_code === draftRules.tagged_deterministic_policy_code)?.policy_id
      || (requiresParentPolicy ? (detInstances[0]?.policy_id || "") : "");
    const draftInstr = draftRules.agent_instructions
      || (normApplies === "QUERIES"
        ? "Answer the customer's query directly by fetching authoritative data from the underlying Core CMS Query APIs."
        : (requiresParentPolicy
          ? `Refer to the parent deterministic policy to verify whether ${humanize(draftCatCode)} is allowed to be logged on this account. If permitted, log the request and share the Service Request ID.`
          : `When handling ${humanize(draftCatCode)}, verify the customer's account details, follow these instructions, and share the logged Service Request ID.`));

    // Deterministic category (strictly FEE, LOAN, BILL, BILLING_CYCLE)
    const detCat = allowedDetCats.includes(state.policyCreateDetCat)
      ? state.policyCreateDetCat
      : (allowedDetCats.includes(draft?.policy_category) ? draft.policy_category : "FEE");
    const feeMethod = state.policyCreateFeeMethod || draftRules.fee_method || "FLAT";
    const feeTypes = [
      "CONVENIENCE_FEE", "LATE_PAYMENT_CHARGE", "ANNUAL_MEMBERSHIP_FEE",
      "JOINING_FEE", "FOREIGN_CURRENCY_MARKUP", "FINANCIAL_CHARGE",
      "CARD_REPLACEMENT_FEE", "LOAN_PROCESSING_FEE", "LOAN_FORECLOSURE_FEE",
      "LOAN_CANCELLATION_FEE",
    ];
    const draftPolicyCode = draft?.policy_code
      || (detCat === "FEE" ? "CONVENIENCE_FEE" : (detCat === "LOAN" ? "LOAN_STANDARD" : (detCat === "BILL" ? "BILL_MINIMUM_DUE" : "BILLING_CYCLE")));
    const draftPolicyName = draft?.policy_name
      || (createSetup === "NON_DETERMINISTIC"
        ? `${humanize(normApplies)} Policy: ${draftCatCode === "*" ? "All Queries" : humanize(draftCatCode)}`
        : `${humanize(detCat)} Policy`);
    const draftEffFrom = draft?.effective_from || todayIso;

    // Extract fixed parameter defaults from draftRules
    const md = draftRules.minimum_due || {};
    const slabs = Array.isArray(draftRules.slabs) ? draftRules.slabs : [
      { upto_paise: 500000, amount_paise: 10000 },
      { upto_paise: 2000000, amount_paise: 35000 },
      { upto_paise: null, amount_paise: 75000 },
    ];
    const firstCycleDay = Array.isArray(draftRules.cycle_dates) && draftRules.cycle_dates[0]
      ? Number(String(draftRules.cycle_dates[0]).split("-")[2] || 5)
      : 5;

    let detParamFieldsHtml = "";
    if (detCat === "FEE") {
      detParamFieldsHtml = `
        <div class="field"><label>Fee Type</label>
          <select name="fee_type">${feeTypes.map((ft) => `<option value="${ft}" ${(draftRules.fee_type || "CONVENIENCE_FEE") === ft ? "selected" : ""}>${esc(humanize(ft))}</option>`).join("")}</select></div>
        <div class="field"><label>Fee Computation Method</label>
          <select id="policy-create-fee-method" name="fee_method">
            <option value="FLAT" ${feeMethod === "FLAT" ? "selected" : ""}>Flat Amount</option>
            <option value="PERCENTAGE" ${feeMethod === "PERCENTAGE" ? "selected" : ""}>Percentage Rate</option>
            <option value="SLAB" ${feeMethod === "SLAB" ? "selected" : ""}>Tiered Slabs</option>
          </select></div>
        <div class="field"><label>Accounting Class</label>
          <select name="fee_class">
            <option value="FEE" ${(draftRules.fee_class || "FEE") === "FEE" ? "selected" : ""}>Fee</option>
            <option value="CHARGE" ${draftRules.fee_class === "CHARGE" ? "selected" : ""}>Charge</option>
          </select></div>
        <div class="field"><label>GST Rate (%)</label>
          <input name="gst_pct" type="number" step="0.01" min="0" value="${((draftRules.gst_bp ?? 1800) / 100).toFixed(2)}" /></div>
        ${feeMethod === "FLAT" ? `
          <div class="field"><label>Flat Fee Amount (INR)</label>
            <input name="flat_amount_inr" type="number" step="0.01" min="1" required value="${((draftRules.flat_amount_paise ?? 25000) / 100).toFixed(2)}" /></div>
        ` : feeMethod === "PERCENTAGE" ? `
          <div class="field"><label>Percentage Rate (%)</label>
            <input name="percentage_pct" type="number" step="0.01" min="0.01" required value="${((draftRules.percentage_bp ?? 200) / 100).toFixed(2)}" /></div>
          <div class="field"><label>Max Cap (INR, optional)</label>
            <input name="cap_inr" type="number" step="0.01" min="0" value="${draftRules.cap_paise ? (draftRules.cap_paise / 100).toFixed(2) : ""}" /></div>
        ` : `
          <div class="field"><label>Slab 1 Up To (INR)</label><input name="slab1_upto_inr" type="number" step="1" value="${((slabs[0]?.upto_paise ?? 500000) / 100).toFixed(0)}" /></div>
          <div class="field"><label>Slab 1 Fee (INR)</label><input name="slab1_amt_inr" type="number" step="1" value="${((slabs[0]?.amount_paise ?? 10000) / 100).toFixed(0)}" /></div>
          <div class="field"><label>Slab 2 Up To (INR)</label><input name="slab2_upto_inr" type="number" step="1" value="${((slabs[1]?.upto_paise ?? 2000000) / 100).toFixed(0)}" /></div>
          <div class="field"><label>Slab 2 Fee (INR)</label><input name="slab2_amt_inr" type="number" step="1" value="${((slabs[1]?.amount_paise ?? 35000) / 100).toFixed(0)}" /></div>
          <div class="field"><label>Above Slab 2 Fee (INR)</label><input name="slab3_amt_inr" type="number" step="1" value="${((slabs[2]?.amount_paise ?? 75000) / 100).toFixed(0)}" /></div>
        `}`;
    } else if (detCat === "LOAN") {
      detParamFieldsHtml = `
        <div class="field"><label>Annual ROI (%)</label><input name="roi_pct" type="number" step="0.01" min="0.01" required value="${((draftRules.roi_bp ?? 1800) / 100).toFixed(2)}" /></div>
        <div class="field"><label>Day Count Convention</label>
          <select name="day_count">${["ACTUAL_365", "THIRTY_360", "ACTUAL_360", "ACTUAL_ACTUAL"].map((dc) =>
            `<option value="${dc}" ${(draftRules.day_count || "ACTUAL_365") === dc ? "selected" : ""}>${esc(humanize(dc))}</option>`).join("")}</select></div>
        <div class="field"><label>Min Tenure (Months)</label><input name="min_tenure_months" type="number" min="1" max="120" required value="${draftRules.min_tenure_months ?? 3}" /></div>
        <div class="field"><label>Max Tenure (Months)</label><input name="max_tenure_months" type="number" min="1" max="120" required value="${draftRules.max_tenure_months ?? 36}" /></div>
        <div class="field"><label>Min Loan Amount (INR)</label><input name="min_amount_inr" type="number" step="1" min="1" required value="${((draftRules.min_amount_paise ?? 100000) / 100).toFixed(0)}" /></div>
        <div class="field"><label>Max Loan Amount (INR)</label><input name="max_amount_inr" type="number" step="1" min="1" required value="${((draftRules.max_amount_paise ?? 50000000) / 100).toFixed(0)}" /></div>
        <div class="field"><label>Foreclosable</label>
          <select name="foreclosable">
            <option value="true" ${draftRules.foreclosable !== false ? "selected" : ""}>Enabled</option>
            <option value="false" ${draftRules.foreclosable === false ? "selected" : ""}>Disabled</option>
          </select></div>
        <div class="field"><label>Cancellable</label>
          <select name="cancellable">
            <option value="true" ${draftRules.cancellable !== false ? "selected" : ""}>Enabled</option>
            <option value="false" ${draftRules.cancellable === false ? "selected" : ""}>Disabled</option>
          </select></div>`;
    } else if (detCat === "BILL") {
      detParamFieldsHtml = `
        <div class="field"><label>Minimum Amount Due (% of TAD)</label><input name="mad_pct" type="number" step="0.01" min="0.01" max="100" required value="${((md.percentage_bp ?? 500) / 100).toFixed(2)}" /></div>
        <div class="field"><label>Minimum Due Floor (INR)</label><input name="mad_floor_inr" type="number" step="1" min="0" required value="${((md.floor_paise ?? 20000) / 100).toFixed(0)}" /></div>
        <div class="field"><label>Max MAD Cap (% of TAD)</label><input name="mad_max_pct" type="number" step="0.01" min="1" max="100" required value="${((md.max_percentage_of_tad_bp ?? 10000) / 100).toFixed(2)}" /></div>`;
    } else if (detCat === "REWARDS") {
      const rewMethod = state.policyCreateRewardsMethod || draftRules.earn_method || "PERCENTAGE";
      const eligVal = Array.isArray(draftRules.eligible_transaction_types)
        ? draftRules.eligible_transaction_types.join(", ")
        : "POS, ECOM, CONTACTLESS, UPI";
      detParamFieldsHtml = `
        <div class="field"><label>Rewards Calculation Method</label>
          <select id="policy-create-rewards-method" name="earn_method" required>
            <option value="PERCENTAGE" ${rewMethod === "PERCENTAGE" ? "selected" : ""}>Percentage of Authorised Transaction</option>
            <option value="FLAT" ${rewMethod === "FLAT" ? "selected" : ""}>Flat Points per Authorised Transaction</option>
          </select></div>
        <div class="field"><label>Eligible Authorised Transaction Types (comma-separated or *)</label>
          <input name="eligible_transaction_types" required value="${esc(eligVal)}" placeholder="POS, ECOM, CONTACTLESS, UPI" /></div>
        ${rewMethod === "PERCENTAGE" ? `
          <div class="field"><label>Reward Rate (% of Transaction Value)</label>
            <input name="rewards_percentage_pct" type="number" step="0.01" min="0.01" max="100" required value="${((draftRules.percentage_bp ?? 200) / 100).toFixed(2)}" /></div>
          <div class="field"><label>Cap Points per Txn (Optional)</label>
            <input name="rewards_cap_points" type="number" min="1" value="${draftRules.cap_points ?? ""}" placeholder="No cap" /></div>
        ` : `
          <div class="field"><label>Flat Points per Transaction</label>
            <input name="rewards_flat_points" type="number" min="1" required value="${draftRules.flat_points ?? 100}" /></div>
          <div class="field"><label>Min Transaction Amount (INR)</label>
            <input name="rewards_min_txn_inr" type="number" step="1" min="0" value="${((draftRules.min_txn_amount_paise ?? 10000) / 100).toFixed(0)}" /></div>
        `}
        <div class="field"><label>Point Liability Value (Paise per Point)</label>
          <input name="redemption_paise_per_point" type="number" min="1" required value="${draftRules.redemption_paise_per_point ?? 25}" /></div>
        <div class="field"><label>Min Redemption Points</label>
          <input name="min_redemption_points" type="number" min="0" required value="${draftRules.min_redemption_points ?? 500}" /></div>`;
    } else {
      detParamFieldsHtml = `
        <div class="field"><label>Statement Cycle Day of Month (1–28)</label><input name="cycle_day" type="number" min="1" max="28" required value="${firstCycleDay}" /></div>
        <div class="field"><label>Calendar Months Back</label><input name="months_back" type="number" min="1" max="24" required value="12" /></div>
        <div class="field"><label>Calendar Months Forward</label><input name="months_forward" type="number" min="1" max="24" required value="12" /></div>`;
    }

    body.innerHTML = `
      <div class="ops-bar" style="margin-bottom:14px">
        <button class="btn btn-secondary btn-sm" type="button" data-policy-create-cancel="1">&#8592; Back to Policies</button>
        <span class="muted">Maker Step · Saved as DRAFT until Checker activates</span>
      </div>
      <div class="card">
        <div class="card-head">
          <div>
            <h2>${draft?.source_id ? "Create New Policy (Copied)" : "Create New Policy"}</h2>
            <p class="hint"><strong>Deterministic</strong> policies configure fixed Fee, Loan, Bill, or Billing Cycle parameters. <strong>Non-Deterministic</strong> policies configure Support, Complaints (tagged to a deterministic policy instance), or Queries (direct API fetch).</p>
          </div>
        </div>
        <div class="field" style="margin-bottom:16px">
          <label>Copy from an Existing Policy (Optional — search any policy across programs)</label>
          <select id="policy-copy-from">
            <option value="">Start from scratch…</option>
            ${state.allPoliciesCatalog.map((ap) => {
              const st = ap.policy_category === "SUPPORT" ? "NON-DETERMINISTIC" : "DETERMINISTIC";
              return `<option value="${esc(ap.policy_id)}" ${draft?.source_id === ap.policy_id ? "selected" : ""}>${esc(ap.policy_name || humanize(ap.policy_code))} · ${esc(ap.program_name || "")} (${esc(st)} / ${esc(humanize(ap.policy_category))})</option>`;
            }).join("")}
          </select>
        </div>
        <form data-form="policy-create" class="form-grid">
          <div class="field"><label>Policy Setup Type</label>
            <select id="policy-create-setup-type" name="policy_setup_type">
              <option value="DETERMINISTIC" selected>Deterministic Policy (Fee / Loan / Bill / Billing Cycle / Rewards)</option>
            </select></div>
          <div class="field"><label>Program</label>
            <select id="policy-create-program" name="program_id" required>
              ${state.programs.map((pr) => `<option value="${esc(pr.program_id)}" ${pr.program_id === createTargetProg ? "selected" : ""}>${esc(pr.program_name)} (${esc(pr.programme_code)})</option>`).join("")}
            </select></div>
          ${createSetup === "NON_DETERMINISTIC" ? `
            <div class="field"><label>Non-Deterministic Category</label>
              <select id="policy-create-applies" name="applies_to_category" required>
                <option value="SUPPORT" ${normApplies === "SUPPORT" ? "selected" : ""}>Support (Service Requests)</option>
                <option value="COMPLAINTS" ${normApplies === "COMPLAINTS" ? "selected" : ""}>Complaints</option>
                <option value="QUERIES" ${normApplies === "QUERIES" ? "selected" : ""}>Queries (Direct API Fetch)</option>
              </select></div>
            <div class="field"><label>${normApplies === "QUERIES" ? "Query Issue Type" : `Exact ${normApplies === "COMPLAINTS" ? "Complaint" : "Support"} Issue Type`}</label>
              <select id="policy-create-cat-code" name="catalogue_code" required>
                ${issueOpts.map((o) => `<option value="${esc(o.code)}" ${o.code === draftCatCode ? "selected" : ""}>${esc(o.label)}</option>`).join("")}
              </select></div>
            ${requiresParentPolicy ? `
              <div class="field full"><label>Parent Deterministic Policy (Required — governs whether ${esc(humanize(draftCatCode))} is allowed)</label>
                <select name="tagged_deterministic_policy_id" required>
                  ${detInstances.map((dp) => `<option value="${esc(dp.policy_id)}" ${dp.policy_id === draftDetId ? "selected" : ""}>#${esc(String(dp.number || "—"))} · ${esc(dp.policy_name || humanize(dp.policy_code))} (${esc(humanize(dp.policy_category))} · v${dp.version} · ${esc(dp.status)})</option>`).join("") || `<option value="">No Fee / Loan / Bill / Billing Cycle policies on this program yet</option>`}
                </select></div>
            ` : (normApplies === "QUERIES" ? `<div class="field full"><div class="hint" style="padding:10px 12px;background:var(--paper);border:1px solid var(--line);border-radius:8px">
                <strong>Direct API Fetch:</strong> Query policies answer customer questions straightforwardly by fetching data from the underlying Core CMS Query APIs — no parent deterministic policy is required.
              </div></div>` : `
              <div class="field full"><label>Parent Deterministic Policy (Optional)</label>
                <select name="tagged_deterministic_policy_id">
                  <option value="" ${!draftDetId ? "selected" : ""}>None — Standalone ${esc(humanize(normApplies))} Policy</option>
                  ${detInstances.map((dp) => `<option value="${esc(dp.policy_id)}" ${dp.policy_id === draftDetId ? "selected" : ""}>#${esc(String(dp.number || "—"))} · ${esc(dp.policy_name || humanize(dp.policy_code))} (${esc(humanize(dp.policy_category))} · v${dp.version} · ${esc(dp.status)})</option>`).join("")}
                </select></div>
            `)}
            <div class="field"><label>Policy Name</label><input name="policy_name" required value="${esc(draftPolicyName)}" /></div>
            <div class="field"><label>Effective from</label><input name="effective_from" type="date" value="${esc(draftEffFrom)}" /></div>
            <div class="field full"><label>Agent Instructions (Plain English)</label>
              <textarea name="agent_instructions" rows="5" required>${esc(draftInstr)}</textarea></div>
          ` : `
            <div class="field"><label>Deterministic Policy Type</label>
              <select id="policy-create-det-cat" name="policy_category" required>
                <option value="FEE" ${detCat === "FEE" ? "selected" : ""}>Fee</option>
                <option value="LOAN" ${detCat === "LOAN" ? "selected" : ""}>Loan</option>
                <option value="BILL" ${detCat === "BILL" ? "selected" : ""}>Bill</option>
                <option value="BILLING_CYCLE" ${detCat === "BILLING_CYCLE" ? "selected" : ""}>Billing Cycle</option>
                <option value="REWARDS" ${detCat === "REWARDS" ? "selected" : ""}>Rewards (Liability Ledger)</option>
              </select></div>
            <div class="field"><label>Policy Code</label><input name="policy_code" required value="${esc(draftPolicyCode)}" /></div>
            <div class="field"><label>Policy Name</label><input name="policy_name" required value="${esc(draftPolicyName)}" /></div>
            <div class="field"><label>Effective from</label><input name="effective_from" type="date" value="${esc(draftEffFrom)}" /></div>
            ${detParamFieldsHtml}
          `}
          <div class="full btn-row">
            <button class="btn" type="submit">Draft New Policy Version</button>
            <button class="btn btn-secondary" type="button" data-policy-create-cancel="1">Cancel</button>
          </div>
        </form>
      </div>`;
    if (typeof renderCrumbs === "function") renderCrumbs();
    if (typeof window.upgradeDlsSelects === "function") window.upgradeDlsSelects(body);
    return;
  }

  body.innerHTML = `
    ${policyProgramSearchCard(selectedProgObj, state.policies.length)}

    <div class="card">
      <div class="card-head">
        <div>
          <h2>Policies</h2>
          <span class="muted">Live versions are read-only</span>
        </div>
        ${canMakePolicy ? `<button class="btn btn-sm" type="button" data-policy-create-open="1">+ New Policy</button>` : ""}
      </div>
      <div class="table-wrap"><table class="data">
        <thead><tr><th>Policy ID</th><th>Policy</th><th>Program</th><th>Setup Type</th><th>Category</th><th class="num">Version</th>
          <th>Status</th><th>Summary / Tagged Policy</th><th></th></tr></thead>
        <tbody>${state.policies.map((p) => {
          const isNonDet = p.policy_setup_type === "NON_DETERMINISTIC"
            || p.policy_setup_type === "SUPPORT"
            || ["SUPPORT", "WAIVER", "FORECLOSURE", "CANCELLATION"].includes(p.policy_category);
          const preview = p.policy_category === "SUPPORT"
            ? `[${p.rules?.applies_to_category || "SUPPORT"}${p.rules?.tagged_deterministic_policy_code ? ` · Det: ${p.rules.tagged_deterministic_policy_code}` : ""}] ${p.rules?.agent_instructions || ""}`
            : (isNonDet ? `[SUPPORT · ${humanize(p.policy_category)}] ${compactRules(p.rules)}` : compactRules(p.rules));
          return `<tr class="row-link" data-policy-open="${esc(p.policy_id)}">
            <td class="mono">#${esc(String(p.number || "—"))}</td>
            <td class="strong" style="color:var(--brand)">${esc(p.policy_name || humanize(p.policy_code))}
              <div class="muted" style="font-size:11px">${esc(humanize(p.policy_code))} · from ${esc(p.effective_from || "—")}</div></td>
            <td>${esc(p.program_name || "—")}</td>
            <td>${badge(isNonDet ? "NON-DETERMINISTIC" : "DETERMINISTIC", isNonDet ? "info" : "plain")}</td>
            <td>${esc(humanize(p.policy_category))}${isNonDet && p.policy_category !== "SUPPORT" ? ` <span class="muted" style="font-size:11px">(Support)</span>` : ""}</td>
            <td class="num mono">v${p.version}</td>
            <td>${badge(p.status, statusTone(p.status))}</td>
            <td style="max-width:280px"><code class="rules" title="${esc(preview)}">${esc(preview.slice(0, 95))}${preview.length > 95 ? "…" : ""}</code></td>
            <td><div class="btn-row">
              ${canMakePolicy ? `<button class="btn btn-quiet btn-sm" type="button" data-policy-copy="${esc(p.policy_id)}">Copy</button>` : ""}
              ${p.status === "DRAFT" && canCheckPolicy
                ? `<button class="btn btn-secondary btn-sm" data-activate-policy="${esc(p.policy_id)}">Approve &amp; Activate</button>`
                : ""}
            </div></td></tr>`;
        }).join("") || `<tr><td colspan="9" class="muted">No policies match the selected filters.</td></tr>`}</tbody>
      </table></div>
    </div>`;
  if (typeof renderCrumbs === "function") renderCrumbs();
}

async function openBlockModal(level, mode) {
  const c = state.context;
  if (!c) return;
  let cardId = null;
  if (level === "CARD") {
    const cards = await api(`${CMS}/accounts/${c.account.account_id}/cards`).catch(() => ({ items: [] }));
    cardId = (cards.items || [])[0]?.card_id;
    if (!cardId) { toast("No card on this account.", "error"); return; }
  }
  $("#modal-title").textContent = `${mode === "TEMPORARY" ? "Temporary" : "Permanent"} block — ${level.toLowerCase()}`;
  $("#modal-body").innerHTML = `
    <form data-form="block-action" class="form-grid">
      <input type="hidden" name="level" value="${esc(level)}" />
      <input type="hidden" name="mode" value="${esc(mode)}" />
      <input type="hidden" name="card_id" value="${esc(cardId || "")}" />
      <div class="field full"><label>Reason</label>
        <input name="reason" required maxlength="200" value="requested by customer" /></div>
      <div class="full"><button class="btn" type="submit">Apply ${mode.toLowerCase()} block</button></div>
    </form>`;
  $("#modal").hidden = false;
}

function compactRules(rules) {
  if (!rules) return "—";
  const text = JSON.stringify(rules);
  return text.length > 90 ? `${text.slice(0, 88)}…` : text;
}

/* ---------------- unhold ---------------- */

async function renderAgents() {
  const body = $("#agents-body");
  if (!body) return;
  const [data, accData, campData, catData] = await Promise.all([
    api(`${CMS}/unhold/agents`).catch(() => ({ items: [] })),
    api(`${CMS}/admin/accounts`).catch(() => ({ items: [] })),
    api(`${CMS}/unhold/campaigns/tasks?limit=50`).catch(() => ({ items: [] })),
    api(`${CMS}/catalogue?category=REQUEST`).catch(() => ({ items: [] })),
  ]);
  state.agents = data.items || [];
  const accounts = accData.items || [];
  const tasks = campData.items || [];
  const firstProgId = accounts[0]?.program_id;
  const feesData = firstProgId
    ? await api(`${CMS}/programs/${encodeURIComponent(firstProgId)}/fees`).catch(() => ({ items: [] }))
    : { items: [] };
  const policyGoverned = new Set([
    "FEE_WAIVER", "INTEREST_WAIVER", "LIMIT_INCREASE",
    "SUPPLEMENTARY_CARD", "ADDON_CARD", "ONE_TIME_SETTLEMENT",
  ]);
  const srOptions = (catData.items || [])
    .filter((e) => policyGoverned.has(e.code))
    .map((e) => ({ code: e.code, label: e.name }));
  const feePolicyOptions = (feesData.items || []).map((f) => f.fee_code);
  const accOptsHtml = accounts.map((acc) => `<option value="${esc(acc.account_id)}">${esc(acc.customer_name || acc.account_number || acc.account_id)} · #${esc(String(acc.number || "—"))} (${esc(acc.program_name || acc.program_id || "")})</option>`).join("");
  body.innerHTML = `<div class="grid grid-3" style="gap:12px">
    ${state.agents.map((a) => `
      <div class="card" style="margin:0">
        <div class="card-head" style="border-bottom:none;padding-bottom:0">
          <div><h2 style="font-size:15px">${esc(a.name)}</h2>
            <div class="muted" style="font-size:11px">${esc(a.code)} · ${esc(a.model)}</div></div>
          ${badge(a.status, a.status === "ACTIVE" ? "ok" : "plain")}
        </div>
        <p class="hint" style="margin:6px 0">${esc(a.persona)}</p>
        <div class="grid grid-2" style="gap:0 12px">
          <div class="list-row"><span class="k">Sessions</span><span class="v">${a.sessions}</span></div>
          <div class="list-row"><span class="k">Actions</span><span class="v">${a.actions}</span></div>
          <div class="list-row"><span class="k">Escalated</span><span class="v">${a.escalated}</span></div>
          <div class="list-row"><span class="k">Money moved</span><span class="v">${money(a.amount_moved_paise)}</span></div>
          ${a.turns !== undefined && a.kind ? `
          <div class="list-row"><span class="k">Turns answered</span><span class="v">${a.turns}</span></div>
          <div class="list-row"><span class="k">Avg reply time</span><span class="v">${a.avg_latency_ms == null ? "—" : a.avg_latency_ms + " ms"}</span></div>
          <div class="list-row"><span class="k">Hand-offs to a person</span><span class="v">${a.handoffs || 0}</span></div>` : ""}
        </div>
        <div class="btn-row" style="margin-top:10px">
          <button class="btn btn-secondary btn-sm" data-agent-sessions="${esc(a.voice_agent_id)}">View sessions</button>
        </div>
      </div>`).join("") || `<div class="card"><p class="hint">No agents registered.</p></div>`}
  </div>

  <div class="card" style="margin-top:16px">
    <div class="card-head">
      <div>
        <h2>Google ADK Multi-Agent Console (Inbound &amp; Outbound)</h2>
        <p class="hint">Talk to the inbound agents as the customer. Each chat is logged as a voice session.</p>
      </div>
      <span class="muted mono">ADK + Gemini Live WS ready</span>
    </div>
    <form data-form="adk-agent-chat" class="form-grid">
      <div class="field"><label>Customer Account</label>
        <select name="account_id" required>${accOptsHtml}</select>
      </div>
      <div class="field"><label>Agent Mode</label>
        <select name="mode">
          <option value="HARNESS">Inbound voice harness: coordinator + specialists (verifies, confirms, remembers the call)</option>
          <option value="PRE_DUE_REMINDER">Outbound: Pre-Due Payment Reminder</option>
          <option value="COLLECTIONS_OTS">Outbound: Delinquency Collections &amp; OTS</option>
          <option value="SURPLUS_REFUND">Outbound: Surplus refund bank details</option>
          <option value="DISPUTE_FORM">Outbound: Dispute form</option>
          <option value="FRAUD_ALERT">Outbound: Unusual spend alert</option>
          <option value="CARD_ACTIVATION">Outbound: Card activation</option>
          <option value="OFFER_INTIMATION">Outbound: Offer call</option>
        </select>
      </div>
      <div class="field"><label>Language</label>
        <select name="language">${typeof languageOptions === "function" ? languageOptions("", true) : `<option value="">Follow the customer</option>`}</select>
      </div>
      <div class="field full"><label>Customer Message</label>
        <input name="message" required placeholder="e.g. What is my outstanding balance? / Please waive my late payment charge of INR 400 / I want a One Time Settlement of INR 10000" />
      </div>
      <div class="full btn-row">
        <button class="btn" type="submit">Send to ADK Agent</button>
        <button class="btn btn-secondary" type="button" data-harness-new-call="1">New call (voice harness)</button>
      </div>
      <p class="hint full">The voice harness keeps one call going per account, bound to the account chosen above. It routes the request, reads back and asks for your yes before changing anything, and shows the state of the call. It asks you to identify yourself (date of birth, father's name or card last four) only when caller verification is switched on (CMS_REQUIRE_CALLER_VERIFICATION, on by default; set it to 0 to never ask).</p>
    </form>
    <div id="adk-chat-output" style="margin-top:14px"></div>
    <div id="vh-root"></div>
  </div>

  <div class="card" style="margin-top:16px" id="outbound-queue">
    <div class="card-head">
      <div>
        <h2>Outbound calls</h2>
        <p class="hint">Calls queued by campaign policies.</p>
      </div>
      <button class="btn btn-sm" type="button" data-run-outbound-campaigns="1">Queue calls</button>
    </div>
    <div class="tabs" role="tablist" style="margin-bottom:8px">${[["", "All"], ["FRAUD_ALERT", "Unusual spend"], ["CARD_ACTIVATION", "Activation"], ["OFFER_INTIMATION", "Offers"], ["SURPLUS_REFUND", "Surplus refund"], ["DISPUTE_FORM", "Dispute form"], ["COLLECTIONS_OTS", "Collections"], ["PRE_DUE_REMINDER", "Pre-due"]].map(([k, l]) => `<button class="tab ${(state.outboundFilter || "") === k ? "is-active" : ""}" role="tab" aria-selected="${(state.outboundFilter || "") === k}" data-outbound-filter="${k}">${l} <span class="muted">${k ? tasks.filter((t) => t.campaign_type === k).length : tasks.length}</span></button>`).join("")}</div>
    <div class="table-wrap"><table class="data">
      <thead><tr><th>Customer</th><th>Call</th><th>Why</th><th class="num">Amount</th><th>Status</th><th>Outcome</th><th>Actions</th></tr></thead>
      <tbody>${tasks.filter((t) => !state.outboundFilter || t.campaign_type === state.outboundFilter).map((t) => {
        const open = ["QUEUED", "IN_PROGRESS", "NO_ANSWER"].includes(t.status);
        const tone = { SURPLUS_REFUND: "brand", DISPUTE_FORM: "warn", COLLECTIONS_OTS: "danger", PRE_DUE_REMINDER: "info", FRAUD_ALERT: "danger", CARD_ACTIVATION: "info", OFFER_INTIMATION: "brand" }[t.campaign_type] || "plain";
        const staff = t.campaign_type === "SURPLUS_REFUND" ? `<button class="btn btn-quiet btn-sm" type="button" data-outbound-bank="${esc(t.task_id)}">Enter bank details</button>`
          : t.campaign_type === "DISPUTE_FORM" ? `<button class="btn btn-quiet btn-sm" type="button" data-outbound-form="${esc(t.reference_id)}">Fill form</button>` : "";
        return `<tr>
          <td class="strong"><a href="#/support/${esc(t.account_id)}" data-open-acct="${esc(t.account_id)}">${esc(t.customer_name)}</a><div class="muted" style="font-size:11px">${esc(t.program_name)} · ${esc(t.customer_mobile || "")}</div></td>
          <td>${badge(humanize(t.campaign_type), tone)}</td>
          <td style="max-width:280px">${esc(t.trigger_reason)}</td>
          <td class="num mono">${money(t.amount_due_paise)}</td>
          <td>${badge(t.status, open ? "warn" : t.status === "DECLINED" ? "plain" : "ok")}${t.attempts ? `<div class="muted" style="font-size:11px">${t.attempts} attempt${t.attempts > 1 ? "s" : ""}</div>` : ""}</td>
          <td style="max-width:240px">${esc(t.outcome_summary || "—")}${t.service_request_id ? `<div><button class="btn btn-quiet btn-sm" data-go-request="${esc(t.service_request_id)}">Open request</button></div>` : ""}</td>
          <td><div class="btn-row">${open ? `<button class="btn btn-secondary btn-sm" type="button" data-call-outbound-task="${esc(t.task_id)}">Call now</button>${staff}
            <button class="btn btn-quiet btn-sm" type="button" data-outbound-noanswer="${esc(t.task_id)}">No answer</button>` : ""}
            ${t.voice_session_id ? `<button class="btn btn-quiet btn-sm" type="button" data-call-session="${esc(t.voice_session_id)}">Transcript</button>` : ""}</div></td>
        </tr>`; }).join("") || `<tr><td colspan="7" class="muted">No calls queued.</td></tr>`}</tbody>
    </table></div>
  </div>

  <div class="card" style="margin-top:16px">
    <div class="card-head">
      <div>
        <h2>Check a request</h2>
        <p class="hint">See whether a request is allowed and who approves it.</p>
      </div>
    </div>
    <form data-form="voice-policy-check" class="form-grid">
      <div class="field"><label>Account</label>
        <select name="account_id" required>${accOptsHtml}</select>
      </div>
      <div class="field"><label>Service Request</label>
        <select name="service_request_code" required>
          ${srOptions.map((o) => `<option value="${o.code}">${esc(o.label)}</option>`).join("")}
        </select>
      </div>
      <div class="field"><label>Fee policy (waivers only)</label>
        <select name="fee_policy_code">
          <option value="">None / Not a fee waiver</option>
          ${feePolicyOptions.map((fc) => `<option value="${fc}">${esc(humanize(fc))}</option>`).join("")}
        </select>
      </div>
      <div class="field"><label>Amount (₹)</label>
        <input name="amount_inr" type="number" step="0.01" min="0" placeholder="e.g. 500" value="400" />
      </div>
      <div class="full btn-row">
        <button class="btn" type="submit">Check</button>
      </div>
    </form>
    <div id="voice-policy-result" style="margin-top:14px"></div>
  </div>`;
}

async function renderCalls(agentId = null) {
  const body = $("#calls-body");
  if (!body) return;
  const query = agentId ? `?agent_id=${encodeURIComponent(agentId)}` : "";
  const data = await api(`${CMS}/unhold/sessions${query}`).catch(() => ({ items: [] }));
  state.calls = data.items || [];
  body.innerHTML = `<div class="card">
    <div class="card-head"><h2>Sessions</h2>
      <span class="muted mono">${state.calls.length}${agentId ? " · filtered" : ""}</span></div>
    <div class="table-wrap"><table class="data">
      <thead><tr><th>Session</th><th>Agent</th><th>Intent</th><th>Outcome</th>
        <th>Sentiment</th><th class="num">Duration</th><th>Started</th></tr></thead>
      <tbody>${state.calls.map((c) => `
        <tr class="row-link" data-call-id="${esc(c.session_id)}">
          <td class="mono strong">${esc(c.session_id.slice(0, 12))}…</td>
          <td>${esc(c.agent_name || c.agent_id)}</td>
          <td>${esc(c.intent || "—")}</td>
          <td>${badge(c.outcome || c.status, c.escalated ? "warn" : "ok")}</td>
          <td>${esc(c.sentiment || "—")}</td>
          <td class="num">${Math.round(c.duration_seconds / 60)}m ${c.duration_seconds % 60}s</td>
          <td class="muted">${shortDateTime(c.started_at)}</td></tr>`).join("")
        || `<tr><td colspan="7" class="muted">No sessions.</td></tr>`}</tbody>
    </table></div>
    <div id="call-detail" style="margin-top:16px"></div>
  </div>`;
}

async function showCallDetail(sessionId) {
  const box = document.getElementById("call-detail");
  if (!box) return;
  const data = await api(`${CMS}/unhold/sessions/${sessionId}`);
  const s = data.session;
  const issues = data.issues || [];
  const ic = data.issue_counts || { total: issues.length, queries: 0, requests: 0, complaints: 0 };
  const transcript = data.transcript || [];
  const catTone = (c) => (c === "COMPLAINT" ? "danger" : c === "REQUEST" ? "info" : "plain");
  const stTone = (st) => (st === "RESOLVED" ? "ok" : st === "PENDING_APPROVAL" ? "warn" : "plain");
  box.innerHTML = `<div class="card" style="margin-top:0">
    <div class="card-head">
      <div>
        <h2>${esc(s.intent || "Live Conversation")}</h2>
        <p class="hint">${esc(s.summary || "Stored conversation transcript, agent actions, and created issues.")}</p>
      </div>
      <span class="muted mono">${shortDateTime(s.started_at)} · ${s.duration_seconds || 0}s · ${esc(s.channel || "VOICE")}</span>
    </div>
    <div class="grid grid-4" style="margin-bottom:14px">
      <div class="list-row"><span class="k">Agent</span><span class="v">${esc(data.agent?.name || "—")}</span></div>
      <div class="list-row"><span class="k">Customer</span><span class="v">${esc(data.customer?.name || "—")} ${data.customer?.mobile ? `<span class="muted">(${esc(data.customer.mobile)})</span>` : ""}</span></div>
      <div class="list-row"><span class="k">Outcome</span><span class="v">${badge(s.outcome || s.status, s.escalated ? "warn" : "ok")}</span></div>
      <div class="list-row"><span class="k">Issues Created</span><span class="v mono">${ic.total} (${ic.queries}Q · ${ic.requests}R · ${ic.complaints}C)</span></div>
    </div>

    <h3 style="margin:14px 0 6px">Created Issues (Queries, Requests &amp; Complaints)</h3>
    <div class="table-wrap"><table class="data">
      <thead><tr><th>Issue ID</th><th>Category</th><th>Type</th><th>Workflow</th><th>Status</th><th>Details</th></tr></thead>
      <tbody>${issues.map((i) => `<tr>
        <td class="mono">${esc(i.service_request_id)}</td>
        <td>${badge(i.category, catTone(i.category))}</td>
        <td class="strong">${esc(humanize(i.catalogue_code || ""))}</td>
        <td class="mono">${esc(i.workflow_type || "—")}</td>
        <td>${badge(i.status, stTone(i.status))}</td>
        <td>${esc((i.description || "").slice(0, 100))}</td></tr>`).join("")
        || `<tr><td colspan="6" class="muted">No issues logged in this conversation.</td></tr>`}</tbody>
    </table></div>

    <h3 style="margin:16px 0 6px">Agent Actions</h3>
    <div class="table-wrap"><table class="data">
      <thead><tr><th>When</th><th>Action</th><th>Reference</th><th>Description</th>
        <th class="num">Amount</th></tr></thead>
      <tbody>${(data.actions || []).map((a) => `<tr>
        <td class="muted mono">${shortDateTime(a.acted_at)}</td>
        <td class="strong">${esc(a.action_type)}</td>
        <td class="mono">${esc(a.reference_id || a.reference_type || "—")}</td>
        <td>${esc(a.description || "")}</td>
        <td class="num">${a.amount_paise ? money(a.amount_paise) : "—"}</td></tr>`).join("")
        || `<tr><td colspan="5" class="muted">No actions recorded.</td></tr>`}</tbody>
    </table></div>

    <h3 style="margin:16px 0 6px">Conversation Transcript (${transcript.length} turns)</h3>
    <div style="display:flex;flex-direction:column;gap:8px;max-height:320px;overflow:auto;padding:10px;background:var(--paper);border:1px solid var(--line);border-radius:10px">
      ${transcript.map((t) => `<div style="padding:8px 10px;border-radius:8px;background:${t.speaker === "CUSTOMER" ? "var(--surface)" : (t.speaker === "SYSTEM" ? "var(--paper)" : "var(--brand-soft, rgba(27,77,255,0.06))")};border:1px solid var(--line)">
        <div style="display:flex;justify-content:space-between;font-size:11px;margin-bottom:3px">
          <strong class="mono">${esc(t.speaker)}</strong>
          <span class="muted mono">#${t.sequence_no} · ${shortDateTime(t.spoken_at)}</span>
        </div>
        <div style="white-space:pre-wrap;font-size:13px">${esc(t.text)}</div>
      </div>`).join("") || `<div class="muted">No transcript turns recorded yet.</div>`}
    </div>
  </div>`;
}

async function renderFootprint() {
  const body = $("#footprint-body");
  if (!body) return;
  const [custDir, recent] = await Promise.all([
    api(`${CRM}/customers?limit=50`).catch(() => ({ items: [] })),
    api(`${CMS}/unhold/sessions?limit=10`).catch(() => ({ items: [] })),
  ]);
  const flatAccounts = [];
  for (const c of (custDir.items || [])) {
    for (const a of (c.accounts || [])) {
      flatAccounts.push({
        account_id: a.account_id,
        customer_name: c.name || c.full_name || c.customer_full_name || "Customer",
        mobile: c.mobile || c.customer_mobile_number || "",
        program_name: a.program_name || a.programme_code || a.program_id || c.program_id || "",
        dpd: a.dpd || 0,
      });
    }
  }
  const studioHtml = typeof window.renderLiveVoiceStudioHtml === "function"
    ? window.renderLiveVoiceStudioHtml(flatAccounts)
    : "";
  const sessions = (recent.items || []).slice(0, 10);
  body.innerHTML = `
    ${studioHtml}
    <div class="card" style="padding:0;overflow:hidden">
      <div class="card-head" style="padding:14px 16px 12px;margin:0;border-bottom:1px solid var(--line)">
        <div>
          <h2 style="margin:0">Last 10 Sessions</h2>
          <p class="hint">Click any session to inspect its full transcript, created service requests, action confidence, mood, and evaluation.</p>
        </div>
        <span class="mono muted">${sessions.length} recent</span>
      </div>
      <div class="table-wrap"><table class="data">
        <thead><tr>
          <th style="white-space:nowrap">Started</th>
          <th style="white-space:nowrap">Agent</th>
          <th style="white-space:nowrap">Direction</th>
          <th style="white-space:nowrap">Outcome</th>
          <th style="white-space:nowrap">Mood</th>
          <th class="num" style="white-space:nowrap">Agent CSAT</th>
          <th style="white-space:nowrap">Human Eval</th>
          <th class="num" style="white-space:nowrap">Duration</th>
        </tr></thead>
        <tbody>${sessions.map((c) => {
          const mood = c.overall_mood || c.sentiment || "—";
          const moodTone = ["POSITIVE", "CALM"].includes(mood) ? "ok" : (["FRUSTRATED", "DISTRESSED", "ANGRY"].includes(mood) ? "bad" : "plain");
          const evBadge = c.human_eval_rating
            ? badge(`★ ${c.human_eval_rating}/5`, c.human_eval_verdict === "FAIL" ? "bad" : (c.human_eval_verdict === "NEEDS_COACHING" ? "warn" : "ok"))
            : `<span class="muted">Pending</span>`;
          return `<tr class="row-link" tabindex="0" data-call-session="${esc(c.session_id)}">
            <td style="white-space:nowrap"><a href="#" class="entity-link" data-call-session="${esc(c.session_id)}">${shortDateTime(c.started_at)}</a></td>
            <td style="white-space:nowrap"><a href="#" class="entity-link" data-open-agent="${esc(c.agent_id)}">${esc(c.agent_name || c.agent_id)}</a></td>
            <td style="white-space:nowrap">${esc(humanize(c.direction || "INBOUND"))}</td>
            <td style="white-space:nowrap">${badge(c.outcome || c.status, c.escalated ? "warn" : "ok")}</td>
            <td style="white-space:nowrap">${mood === "—" ? "—" : badge(humanize(mood), moodTone)}</td>
            <td class="num" style="white-space:nowrap">${c.agent_csat_score != null ? `<strong>${c.agent_csat_score}/5</strong>` : "—"}</td>
            <td style="white-space:nowrap">${evBadge}</td>
            <td class="num" style="white-space:nowrap">${Math.floor((c.duration_seconds || 0) / 60)}m ${(c.duration_seconds || 0) % 60}s</td>
          </tr>`;
        }).join("")
          || `<tr><td colspan="8" class="muted" style="padding:16px">No sessions recorded yet. Start a live call above.</td></tr>`}</tbody>
      </table></div>
    </div>`;
}

/* ---------------- simulator ---------------- */

async function renderSimulator() {
  if (!window._simWfWired) {
    window._simWfWired = true;
    document.addEventListener("click", async (e) => {
      const btn = e.target.closest("[data-sim-wf-run]");
      if (!btn) return;
      const code = btn.dataset.simWfRun;
      const cleanFirst = btn.dataset.simWfClean === "1";
      const origText = btn.textContent;
      btn.disabled = true;
      btn.textContent = cleanFirst ? "Cleaning & running all workflows…" : "Running…";
      try {
        const out = await api(`${CMS}/simulations/workflows/run`, {
          method: "POST",
          body: { workflow_code: code, clean_first: cleanFirst },
        });
        toast(`Executed ${out.workflows_run} simulator workflow(s) successfully.`, "ok");
        renderSimulator();
      } catch (err) {
        toast(err.message || "Workflow execution failed.", "error");
        btn.disabled = false;
        btn.textContent = origText;
      }
    });
  }
  const [programs, clients, wfResp] = await Promise.all([
    api(`${CMS}/programs`).catch(() => ({ items: [] })),
    api(`${CMS}/clients`).catch(() => ({ items: [] })),
    api(`${CMS}/simulations/workflows`).catch(() => ({ items: [] })),
  ]);
  state.programs = programs.items || [];
  state.clients = clients.items || [];
  state.seededWorkflows = wfResp.items || [];
  state.simulation = state.simulation || null;

  const policyCounts = {};
  await Promise.all(state.programs.map(async (p) => {
    const data = await api(`${CMS}/programs/${encodeURIComponent(p.program_id)}/policies`)
      .catch(() => ({ items: [] }));
    policyCounts[p.program_id] = (data.items || []).length;
  }));

  $("#sim-body").innerHTML = `
    <div class="card" style="margin-bottom:16px;padding:0;overflow:hidden;border:1.5px solid var(--brand)">
      <div class="card-head" style="padding:14px 16px 12px;margin:0;border-bottom:1px solid var(--line);flex-wrap:wrap;gap:10px">
        <div>
          <h2 style="margin:0">Seeded Simulator Workflows</h2>
          <p class="hint">Generate 100% consistent dummy data through the real Simulator engine &amp; EOD/SOD batch (preserving Programs &amp; Policies) to test every calling agent, query, SR, fee, loan, dispute, and delinquency bucket.</p>
        </div>
        <div class="btn-row">
          <button class="btn btn-sm" type="button" data-sim-wf-run="ALL" data-sim-wf-clean="1">Clean Data &amp; Run All ${state.seededWorkflows.length} Workflows</button>
        </div>
      </div>
      <div class="table-wrap"><table class="data">
        <thead><tr>
          <th>Workflow</th>
          <th style="white-space:nowrap">Test Customer &amp; Mobile</th>
          <th style="white-space:nowrap">KBA Details</th>
          <th>Covered Queries, SRs &amp; Scenarios</th>
          <th style="white-space:nowrap">Action</th>
        </tr></thead>
        <tbody>${state.seededWorkflows.map((w) => `<tr>
          <td><div class="strong">${esc(w.name)}</div><div class="muted" style="font-size:11.5px">${esc(w.description)}</div></td>
          <td style="white-space:nowrap"><div class="strong">${esc(w.customer_name)}</div><div class="mono muted" style="font-size:11.5px">${esc(w.mobile)} · ${esc(w.program_code)}</div></td>
          <td style="white-space:nowrap;font-size:11.5px"><div>F: ${esc(w.father_name)}</div><div>M: ${esc(w.mother_name)}</div><div class="mono muted">PIN: ${esc(w.permanent_pincode)} / ${esc(w.delivery_pincode)}</div></td>
          <td style="min-width:200px">${(w.coverage || []).slice(0, 6).map((c) => badge(humanize(c), "plain")).join(" ")}${(w.coverage || []).length > 6 ? ` <span class="muted">+${w.coverage.length - 6}</span>` : ""}</td>
          <td style="white-space:nowrap"><button class="btn btn-secondary btn-sm" type="button" data-sim-wf-run="${esc(w.code)}">Run</button></td>
        </tr>`).join("")}</tbody>
      </table></div>
    </div>

    <div class="card" style="margin-bottom:16px">
      <div class="card-head"><h2>Programs</h2>
        <span class="muted mono">${state.programs.length} configured</span></div>
      <div class="table-wrap"><table class="data">
        <thead><tr><th>Code</th><th>Program</th><th>Product</th><th class="num">Interest-free</th>
          <th class="num">GST</th><th class="num">Policies</th><th>Status</th></tr></thead>
        <tbody>${state.programs.map((p) => `<tr>
          <td class="mono strong">${esc(p.programme_code || "—")}</td>
          <td>${esc(p.program_name)}</td>
          <td class="mono">${esc(p.product_id)}</td>
          <td class="num">${p.interest_free_days ?? 0} days</td>
          <td class="num">${(p.gst_bp || 0) / 100}%</td>
          <td class="num">${policyCounts[p.program_id] ?? 0}</td>
          <td>${badge(p.status || "ACTIVE")}</td></tr>`).join("")}</tbody>
      </table></div>
    </div>
    <div class="card" style="margin-bottom:16px">
      <div class="card-head"><h2>New simulation</h2></div>
      <form data-form="sim-create" class="form-grid">
        <div class="field"><label>Name</label><input name="name" required value="Sandbox book" /></div>
        <div class="field"><label>Start date</label>
          <input name="start_date" type="date" value="${new Date().toISOString().slice(0,10)}" required /></div>
        <div class="field"><label>Program</label>
          <select name="program_id">${optionList(state.programs, "program_id", (p) => p.program_name)}</select></div>
        <div class="field"><label>Limit (INR)</label>
          <input name="limit" type="number" step="0.01" value="50000" /></div>
        <div class="full"><button class="btn" type="submit">Create with one account</button></div>
      </form>
    </div>
    <div id="sim-detail"></div>`;
  renderSimulationDetail();
}

function simulationId() { return state.simulation?.simulation_id; }

async function renderSimulationDetail() {
  const box = $("#sim-detail");
  if (!box) return;
  if (!state.simulation) {
    box.innerHTML = `<div class="card"><p class="hint">No simulation selected yet.</p></div>`;
    return;
  }
  const sim = await api(`${CMS}/simulations/${state.simulation.simulation_id}`);
  state.simState = sim;
  box.innerHTML = `
    <div class="card" style="margin-bottom:16px">
      <div class="card-head"><h2>${esc(sim.name)}</h2>
        <span class="muted mono">current date ${esc(sim.current_date)}</span></div>
      <div class="btn-row">
        <button class="btn btn-secondary btn-sm" data-action="sim-advance" data-days="1">Advance 1 day</button>
        <button class="btn btn-secondary btn-sm" data-action="sim-advance" data-days="7">Advance 7 days</button>
        <button class="btn btn-secondary btn-sm" data-action="sim-advance" data-days="30">Advance 30 days</button>
      </div>
      <form data-form="sim-spend" class="form-grid" style="margin-top:14px">
        <div class="field"><label>Account</label>
          <select name="account_id">${optionList(sim.accounts, "account_id",
            (a) => `${a.customer_name} · ${a.account_id.slice(0, 10)}…`)}</select></div>
        <div class="field"><label>Amount (INR)</label>
          <input name="amount" type="number" step="0.01" required value="2500" /></div>
        <div class="field"><label>Merchant</label><input name="merchant" value="Sim Merchant" /></div>
        <div class="field" style="justify-content:flex-end">
          <button class="btn" type="submit">Spend</button></div>
      </form>
    </div>
    <div class="card">
      <div class="card-head"><h2>Accounts</h2><span class="muted mono">${sim.accounts.length}</span></div>
      <div class="table-wrap"><table class="data">
        <thead><tr><th>Customer</th><th>Account</th><th class="num">Outstanding</th>
          <th class="num">Billed</th><th>Latest statement</th></tr></thead>
        <tbody>${sim.accounts.map((a) => `
          <tr><td class="strong">${esc(a.customer_name)}</td>
          <td class="mono">${esc(a.account_id.slice(0, 14))}…</td>
          <td class="num">${money(a.outstanding_paise)}</td>
          <td class="num">${money(a.billed_paise)}</td>
          <td>${a.bills.length ? `${a.bills[0].statement_date} · ${money(a.bills[0].total_due_paise)} · ${badge(a.bills[0].status)}` : "—"}</td></tr>`).join("")
          || `<tr><td colspan="5" class="muted">No accounts.</td></tr>`}</tbody>
      </table></div>
    </div>
    <div class="card" style="margin-top:16px">
      <div class="card-head"><h2>Account actions</h2>
        <span class="muted">blocking, EMI conversion and closure on a simulated account</span></div>
      <div class="field" style="max-width:420px;margin-bottom:12px">
        <label>Account</label>
        <select id="sim-action-account">${optionList(sim.accounts, "account_id",
          (a) => `${a.customer_name} · ${a.account_id.slice(0, 10)}…`)}</select>
      </div>
      <div class="btn-row">
        <button class="btn btn-secondary btn-sm" data-sim-action="card-temp">Temporary card block</button>
        <button class="btn btn-secondary btn-sm" data-sim-action="card-perm">Permanent card block</button>
        <button class="btn btn-secondary btn-sm" data-sim-action="account-temp">Temporary account block</button>
      </div>
      <div class="btn-row" style="margin-top:10px">
        <button class="btn btn-secondary btn-sm" data-sim-action="convert">Convert a purchase to EMI</button>
        <button class="btn btn-secondary btn-sm" data-sim-action="foreclose">Foreclose a loan</button>
        <button class="btn btn-secondary btn-sm" data-sim-action="cancel">Cancel a loan</button>
      </div>
      <div id="sim-action-out" class="hint" style="margin-top:10px"></div>
    </div>`;
}

document.addEventListener("submit", async (e) => {
  if (e.target.closest("#a360-search-form")) {
    e.preventDefault();
    const q = $("#a360-customer-search")?.value?.trim() || "";
    renderLanding(q);
    return;
  }
  const form = e.target.closest("form[data-form]");
  if (!form) return;
  const kind = form.dataset.form;
  if (kind === "txn-filter") {
    e.preventDefault();
    const values = Object.fromEntries(new FormData(form).entries());
    state.txFilters = { q: values.q || "", billed: values.billed || "",
                        merchant: values.merchant || "", from: values.from || "",
                        to: values.to || "" };
    renderAccountPanel();
    return;
  }
  // The agent chat and request check are handled further down this listener.
  if (!kind || !(kind.startsWith("sim-") || kind === "adk-agent-chat" || kind === "voice-policy-check")) return;
  e.preventDefault();
  const data = Object.fromEntries(new FormData(form).entries());
  try {
    if (kind === "sim-create") {
      if (!state.clients?.length) { toast("No client configured.", "error"); return; }
      const out = await api(`${CMS}/simulations`, {
        method: "POST",
        body: { client_id: state.clients[0].client_id, simulation_name: data.name,
                start_date: data.start_date },
      });
      await api(`${CMS}/simulations/${out.simulation_id}/accounts`, {
        method: "POST",
        body: { program_id: data.program_id, customer_name: "Sim Customer",
                allocated_limit_paise: rupeesToPaise(data.limit) },
      });
      state.simulation = out;
      toast("Simulation created.", "ok");
      await renderSimulationDetail();
    }
    if (kind === "block-action") {
    const url = data.level === "CARD"
      ? `${CMS}/cards/${data.card_id}/block?mode=${data.mode}`
      : `${CMS}/accounts/${state.context.account.account_id}/block?mode=${data.mode}`;
    try {
      const result = await api(url, { method: "POST", body: { reason: data.reason } });
      $("#modal").hidden = true;
      toast(`${data.mode} ${data.level.toLowerCase()} block applied (${result.alias}).`, "ok");
      selectAccount(state.accountId);
    } catch (err) { toast(`${err.code}: ${err.message}`, "error"); }
    return;
  }
  if (kind === "txn-filter") {
    state.txFilters = { q: data.q || "", billed: data.billed || "",
                        merchant: data.merchant || "", from: data.from || "",
                        to: data.to || "" };
    renderAccountPanel();
    return;
  }
  if (kind === "adk-agent-chat") {
    const out = document.getElementById("adk-chat-output");
    try {
      const harness = (data.mode || "INBOUND") === "HARNESS";
      state.harnessSessions = state.harnessSessions || {};
      const res = await api(`${CMS}/unhold/chat`, {
        method: "POST",
        body: {
          account_id: data.account_id,
          mode: data.mode || "INBOUND",
          message: data.message,
          ...(harness && state.harnessSessions[data.account_id]
            ? { session_id: state.harnessSessions[data.account_id] } : {}),
          language: data.language || null,
        },
      });
      if (harness) state.harnessSessions[data.account_id] = res.session_id;
      const harnessInfo = harness ? `
            <div class="btn-row" style="margin-bottom:8px">
              ${badge(res.state, res.state === "ESCALATED" ? "danger" : "info")}
              ${badge(res.agent, "plain")}
              ${badge(res.language, "plain")}
              <span class="muted mono" style="font-size:11px">${esc(String(res.usage?.input_tokens ?? 0))} in / ${esc(String(res.usage?.output_tokens ?? 0))} out tokens · about $${esc(((res.usage?.cost_usd_micros ?? 0) / 1e6).toFixed(5))} (estimate) · ${esc(String(res.usage?.latency_ms ?? 0))} ms</span>
            </div>
            ${res.confirmation ? `<div class="hint" style="margin-bottom:8px">Waiting for the caller's answer: ${esc(res.confirmation.read_back || "")}</div>` : ""}
            ${res.warnings?.length ? `<div class="hint" style="margin-bottom:8px">${esc(res.warnings.join(" · "))}</div>` : ""}` : "";
      if (out) {
        out.innerHTML = `
          <div class="kv" style="background:var(--paper);border:1px solid var(--line-strong);padding:14px 16px">
            <div style="display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;margin-bottom:8px">
              <strong>Agent Reply</strong>
              <div class="btn-row">
                ${badge(res.engine, "info")}
                ${res.language ? badge(typeof languageLabel === "function" ? languageLabel(res.language) : res.language, "plain") : ""}
                ${badge(`Session: ${res.session_id.slice(0, 12)}…`, "plain")}
              </div>
            </div>
            ${harnessInfo}
            <div style="white-space:pre-wrap;line-height:1.5">${esc(res.reply)}</div>
            ${typeof confidenceLine === "function" ? confidenceLine(res.confidence) : ""}
            ${res.logged_actions?.length ? `
              <div class="table-wrap" style="margin-top:12px"><table class="data">
                <thead><tr><th>Action Type</th><th>Reference</th><th>Description</th></tr></thead>
                <tbody>${res.logged_actions.map((a) => `
                  <tr>
                    <td>${badge(a.action_type, "ok")}</td>
                    <td class="mono">${esc(a.reference_id || "—")}</td>
                    <td>${esc(a.description)}</td>
                  </tr>`).join("")}</tbody>
              </table></div>` : ""}
          </div>`;
      }
      toast("ADK agent turn completed & logged.", "ok");
    } catch (err) {
      if (out) out.innerHTML = `<div class="hint" style="color:var(--red)">${esc(err.message)}</div>`;
      toast(`${err.code || "ERROR"}: ${err.message}`, "error");
    }
    return;
  }
  if (kind === "voice-policy-check") {
    const out = document.getElementById("voice-policy-result");
    try {
      const reqBody = {
        account_id: data.account_id,
        service_request_code: data.service_request_code,
        fee_policy_code: data.service_request_code === "FEE_WAIVER" ? (data.fee_policy_code || null) : null,
        requested_amount_paise: data.amount_inr ? rupeesToPaise(data.amount_inr) : null,
      };
      const res = await api(`${CMS}/unhold/policy-check`, { method: "POST", body: reqBody });
      const tone = res.decision === "AUTO_RESOLVE" ? "ok" : (res.decision === "REQUIRE_APPROVAL" ? "warn" : "bad");
      if (out) {
        out.innerHTML = `
          <div class="kv" style="background:var(--paper);border:1px solid var(--line-strong);padding:14px 16px">
            <div style="display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap">
              <div>
                <strong>${esc(res.policy ? res.policy.policy_name : humanize(res.service_request_code))}</strong>
                <div class="hint">${esc(res.summary || "")}</div>
              </div>
              <div class="btn-row">
                ${badge(res.decision, tone)}
                ${res.approval_team ? badge(`Team: ${humanize(res.approval_team)}`, "info") : ""}
                ${res.workflow_type ? badge(res.workflow_type, "plain") : ""}
              </div>
            </div>
            ${res.gating_checks?.length ? `
              <div class="table-wrap" style="margin-top:12px"><table class="data">
                <thead><tr><th>Gating Criterion</th><th>Required</th><th>Account Actual</th><th>Result</th></tr></thead>
                <tbody>${res.gating_checks.map((c) => `
                  <tr>
                    <td class="strong">${esc(c.label)}</td>
                    <td>${esc(c.required)}</td>
                    <td class="mono">${esc(c.actual)}</td>
                    <td>${badge(c.passed ? "PASS" : "FAIL", c.passed ? "ok" : "bad")}</td>
                  </tr>`).join("")}</tbody>
              </table></div>` : ""}
            ${res.matched_slab ? `
              <div class="hint" style="margin-top:10px">
                <strong>Matched Slab:</strong> ${esc(res.matched_slab.label || "Configured slab")}
                (${money(res.matched_slab.min_amount_paise || 0)} – ${res.matched_slab.max_amount_paise != null ? money(res.matched_slab.max_amount_paise) : "Unbounded"})
                → <strong>${esc(humanize(res.matched_slab.action))}</strong>${res.matched_slab.approval_team ? ` by <strong>${esc(humanize(res.matched_slab.approval_team))}</strong>` : ""}
              </div>` : ""}
          </div>`;
      }
    } catch (err) {
      if (out) out.innerHTML = `<div class="hint" style="color:var(--red)">${esc(err.message)}</div>`;
      toast(`${err.code || "ERROR"}: ${err.message}`, "error");
    }
    return;
  }
  if (kind === "program-create") {
    try {
      await api(`${CMS}/programs`, {
        method: "POST",
        body: {
          client_id: data.client_id,
          product_id: data.product_id,
          programme_code: data.programme_code.trim().toUpperCase(),
          program_name: data.program_name.trim(),
          default_bill_type: data.default_bill_type || "STANDARD_MAD_TAD",
          interest_free_days: Number(data.interest_free_days || 0),
          grace_days: Number(data.grace_days || 0),
          gst_bp: Number(data.gst_bp || 1800),
        },
      });
      toast("New program drafted (DRAFT). A Checker must approve and activate it.", "ok");
      state.creatingProgram = false;
      renderPrograms();
    } catch (err) { toast(`${err.code || "ERROR"}: ${err.message}`, "error"); }
    return;
  }
  if (kind === "policy-create") {
    try {
      const targetProg = data.program_id || state.policyProgram;
      const isNonDet = data.policy_setup_type === "NON_DETERMINISTIC" || data.policy_setup_type === "SUPPORT";
      let bodyPayload;
      if (isNonDet) {
        const applies = (data.applies_to_category || "SUPPORT").toUpperCase();
        const catCode = (data.catalogue_code || "*").trim();
        const codeSlug = catCode === "*" ? `SUPPORT_BASE_${applies}` : `SUPPORT_${catCode}`;
        const rules = {
          policy_setup_type: "NON_DETERMINISTIC",
          applies_to_category: applies,
          catalogue_code: catCode,
          agent_instructions: data.agent_instructions,
        };
        if (data.tagged_deterministic_policy_id) {
          rules.tagged_deterministic_policy_id = data.tagged_deterministic_policy_id;
        }
        if (applies === "QUERIES") {
          rules.require_policy_lookup = false;
        }
        bodyPayload = {
          policy_code: codeSlug,
          policy_category: "SUPPORT",
          policy_name: data.policy_name,
          rules,
          effective_from: data.effective_from || undefined,
          description: `Non-deterministic ${applies} policy (${catCode}).`,
        };
      } else {
        const cat = (data.policy_category || "FEE").toUpperCase();
        let rules = {};
        if (cat === "FEE") {
          const method = (data.fee_method || "FLAT").toUpperCase();
          rules = {
            fee_type: data.fee_type || "CONVENIENCE_FEE",
            fee_method: method,
            fee_class: data.fee_class || "FEE",
            gst_bp: Math.round(Number(data.gst_pct || 18) * 100),
          };
          if (method === "FLAT") {
            rules.flat_amount_paise = rupeesToPaise(data.flat_amount_inr || 250);
          } else if (method === "PERCENTAGE") {
            rules.percentage_bp = Math.round(Number(data.percentage_pct || 2) * 100);
            if (data.cap_inr) rules.cap_paise = rupeesToPaise(data.cap_inr);
          } else {
            rules.slabs = [
              { upto_paise: rupeesToPaise(data.slab1_upto_inr || 5000), amount_paise: rupeesToPaise(data.slab1_amt_inr || 100) },
              { upto_paise: rupeesToPaise(data.slab2_upto_inr || 20000), amount_paise: rupeesToPaise(data.slab2_amt_inr || 350) },
              { upto_paise: null, amount_paise: rupeesToPaise(data.slab3_amt_inr || 750) },
            ];
          }
        } else if (cat === "LOAN") {
          rules = {
            roi_bp: Math.round(Number(data.roi_pct || 18) * 100),
            day_count: data.day_count || "ACTUAL_365",
            min_tenure_months: Number(data.min_tenure_months || 3),
            max_tenure_months: Number(data.max_tenure_months || 36),
            min_amount_paise: rupeesToPaise(data.min_amount_inr || 1000),
            max_amount_paise: rupeesToPaise(data.max_amount_inr || 500000),
            foreclosable: data.foreclosable !== "false",
            cancellable: data.cancellable !== "false",
          };
        } else if (cat === "BILL") {
          rules = {
            minimum_due: {
              percentage_bp: Math.round(Number(data.mad_pct || 5) * 100),
              floor_paise: rupeesToPaise(data.mad_floor_inr || 200),
              max_percentage_of_tad_bp: Math.round(Number(data.mad_max_pct || 100) * 100),
            },
          };
        } else if (cat === "REWARDS") {
          const method = (data.earn_method || "PERCENTAGE").toUpperCase();
          const elig = String(data.eligible_transaction_types || "*")
            .split(",")
            .map((s) => s.trim().toUpperCase())
            .filter(Boolean);
          rules = {
            earn_method: method,
            eligible_transaction_types: elig.length ? elig : ["*"],
            redemption_paise_per_point: Number(data.redemption_paise_per_point || 25),
            min_redemption_points: Number(data.min_redemption_points || 0),
          };
          if (method === "PERCENTAGE") {
            rules.percentage_bp = Math.round(Number(data.rewards_percentage_pct || 2) * 100);
            if (data.rewards_cap_points) rules.cap_points = Number(data.rewards_cap_points);
          } else {
            rules.flat_points = Number(data.rewards_flat_points || 100);
            rules.min_txn_amount_paise = rupeesToPaise(data.rewards_min_txn_inr || 0);
          }
        } else if (cat === "BILLING_CYCLE") {
          const day = Math.min(28, Math.max(1, Number(data.cycle_day || 5)));
          const back = Math.max(1, Number(data.months_back || 12));
          const fwd = Math.max(1, Number(data.months_forward || 12));
          const now = new Date();
          const dates = [];
          for (let off = -back; off <= fwd; off++) {
            const d = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth() + off, day));
            dates.push(d.toISOString().slice(0, 10));
          }
          rules = { cycle_dates: Array.from(new Set(dates)).sort() };
        }
        bodyPayload = {
          policy_code: data.policy_code.trim().toUpperCase(),
          policy_category: cat,
          policy_name: data.policy_name.trim(),
          rules,
          effective_from: data.effective_from || undefined,
        };
      }
      await api(`${CMS}/programs/${encodeURIComponent(targetProg)}/policies`, {
        method: "POST",
        body: bodyPayload,
      });
      toast("New policy version drafted (DRAFT). A Checker must approve and activate it.", "ok");
      state.creatingPolicy = false;
      state.policyCopyDraft = null;
      renderPolicies();
    } catch (err) { toast(`${err.code || "ERROR"}: ${err.message}`, "error"); }
    return;
  }
  if (kind === "channel-set") {
    try {
      await api(`${CMS}/accounts/${state.accountId}/service-requests`, {
        method: "POST",
        body: { catalogue_code: "CHANNEL_LIMIT_UPDATE",
                subject: `${data.channel} access and limits`,
                parameters: { channel: data.channel,
                              enabled: data.enabled === "true",
                              per_transaction_paise: data.per_transaction
                                ? rupeesToPaise(data.per_transaction) : null,
                              daily_paise: data.daily ? rupeesToPaise(data.daily) : null,
                              reason: data.reason } },
      });
      toast(`${data.channel}: limit change raised, pending approval.`, "ok");
      state.accountTab = "requests";
      renderSupport();
    } catch (err) { toast(`${err.code}: ${err.message}`, "error"); }
    return;
  }
  if (kind === "sim-spend") {
      await api(`${CMS}/simulations/${simulationId()}/transactions`, {
        method: "POST",
        body: { account_id: data.account_id, amount_paise: rupeesToPaise(data.amount),
                merchant: data.merchant },
      });
      toast("Transaction posted.", "ok");
      await renderSimulationDetail();
    }
  } catch (err) {
    toast(`${err.code}: ${err.message}`, "error");
  }
});

document.addEventListener("click", async (e) => {
  const issue = e.target.closest("[data-upi-issue]");
  if (issue) {
    try {
      await api(`${CMS}/accounts/${state.accountId}/upi-handles`, {
        method: "POST", body: {} });
      toast("UPI handle issued.", "ok");
      renderAccountPanel();
    } catch (err) { toast(`${err.code}: ${err.message}`, "error"); }
    return;
  }
  const block = e.target.closest("[data-upi-block]");
  const unblock = e.target.closest("[data-upi-unblock]");
  if (block || unblock) {
    try {
      await api(`${CMS}/upi-handles/${(block || unblock).dataset[block ? "upiBlock" : "upiUnblock"]}`, {
        method: "PATCH", body: { status: block ? "BLOCKED" : "ACTIVE" } });
      toast(`UPI handle ${block ? "blocked" : "unblocked"}.`, "ok");
      renderAccountPanel();
    } catch (err) { toast(`${err.code}: ${err.message}`, "error"); }
    return;
  }
  const toggle = e.target.closest("[data-channel-toggle]");
  if (toggle) {
    const channel = toggle.dataset.channelToggle;
    try {
      await api(`${CMS}/accounts/${state.accountId}/service-requests`, {
        method: "POST",
        body: { catalogue_code: "CHANNEL_LIMIT_TOGGLE",
                subject: `${channel} ${toggle.dataset.enabled === "true" ? "on" : "off"}`,
                parameters: { channel, enabled: toggle.dataset.enabled === "true",
                              reason: "raised from the console" } },
      });
      toast(`${channel}: request raised, pending approval.`, "ok");
      state.accountTab = "requests";
      renderSupport();
    } catch (err) { toast(`${err.code}: ${err.message}`, "error"); }
    return;
  }
  const resolve = e.target.closest("[data-resolve-request]");
  if (resolve) {
    try {
      await api(`${CMS}/service-requests/${resolve.dataset.resolveRequest}/resolve`, {
        method: "POST",
        body: { resolution: resolve.dataset.resolution, user_code: "ops.two",
                reason: "reviewed in the console" },
      });
      toast(`Request ${resolve.dataset.resolution.toLowerCase()}.`, "ok");
      renderAccountPanel();
    } catch (err) { toast(`${err.code}: ${err.message}`, "error"); }
    return;
  }
  const action = e.target.closest('[data-action="sim-advance"]');
  if (!action) return;
  try {
    const out = await api(`${CMS}/simulations/${simulationId()}/advance`, {
      method: "POST", body: { days: Number(action.dataset.days) },
    });
    const billing = (out.runs || []).filter((r) => r.day_type === "BILLING_CYCLE_END");
    toast(`Advanced to ${out.current_date}${billing.length ? " · billing cycle ended" : ""}.`,
          "ok");
    await renderSimulationDetail();
  } catch (err) {
    toast(`${err.code}: ${err.message}`, "error");
  }
});

/* ---------------- batch (Day Types & Job Sequence only) ---------------- */

const DAY_TYPE_DESC = {
  NORMAL: "Standard business day with regular EOD postings, ageing, and SOD housekeeping.",
  BILLING_CYCLE_END: "Statement generation day: compiles unbilled entries, issues bills, and generates PDFs.",
  PAYMENT_DUE_DATE: "Payment due date: evaluates MAD satisfaction and flags overdue bills.",
  REAL_DUE_DATE: "Post-grace due date: accrues late payment charges and updates delinquency buckets.",
};

async function renderBatch() {
  const body = $("#batch-body");
  if (!body) return;
  const schedule = await api(`${CMS}/jobs/schedule`).catch(() => ({ day_types: [] }));
  state.schedule = schedule.day_types || [];

  if (!state.selectedDayType) {
    body.innerHTML = `
      <div class="card">
        <div class="card-head">
          <div>
            <h2>Day Types</h2>
            <p class="hint">Open a day type to see its EOD and SOD jobs in order.</p>
          </div>
          <span class="muted mono">${state.schedule.length} day types</span>
        </div>
        <div class="table-wrap"><table class="data">
          <thead><tr><th>Day Type</th><th>Description</th><th class="num">EOD Jobs</th>
            <th class="num">SOD Jobs</th><th class="num">Total Jobs</th></tr></thead>
          <tbody>${state.schedule.map((block) => {
            const eod = (block.jobs || []).filter((j) => j.phase === "EOD").length;
            const sod = (block.jobs || []).filter((j) => j.phase === "SOD").length;
            return `<tr class="row-link" data-daytype-open="${esc(block.day_type)}">
              <td class="strong" style="color:var(--brand)">${esc(humanize(block.day_type))}</td>
              <td class="muted">${esc(DAY_TYPE_DESC[block.day_type] || "Configured batch day type.")}</td>
              <td class="num mono">${eod}</td>
              <td class="num mono">${sod}</td>
              <td class="num mono strong">${(block.jobs || []).length}</td>
            </tr>`;
          }).join("") || `<tr><td colspan="5" class="muted">No day types configured.</td></tr>`}</tbody>
        </table></div>
      </div>`;
    return;
  }

  const block = state.schedule.find((b) => b.day_type === state.selectedDayType);
  if (!block) { state.selectedDayType = null; return renderBatch(); }
  const jobs = [...(block.jobs || [])].sort((a, b) => (a.sequence_no || 0) - (b.sequence_no || 0));
  const eodCount = jobs.filter((j) => j.phase === "EOD").length;
  const sodCount = jobs.filter((j) => j.phase === "SOD").length;

  body.innerHTML = `
    <div class="ops-bar" style="margin-bottom:14px">
      <button class="btn btn-secondary btn-sm" type="button" data-daytype-back="1">&#8592; Back to Day Types</button>
      ${badge(block.day_type, "brand")}
    </div>
    <div class="card" style="margin-bottom:16px">
      <div class="card-head">
        <div>
          <h2>${esc(humanize(block.day_type))}</h2>
          <p class="hint">${esc(DAY_TYPE_DESC[block.day_type] || "")}</p>
        </div>
      </div>
      <div class="grid grid-3" style="margin-top:8px">
        <div class="stat"><div class="stat-label">Total Configured Jobs</div><div class="stat-value">${jobs.length}</div></div>
        <div class="stat"><div class="stat-label">End of Day (EOD)</div><div class="stat-value">${eodCount}</div></div>
        <div class="stat"><div class="stat-label">Start of Day (SOD)</div><div class="stat-value">${sodCount}</div></div>
      </div>
    </div>
    <div class="card">
      <div class="card-head">
        <h2>Configured Jobs &amp; Execution Sequence</h2>
        <span class="muted mono">${jobs.length} steps in order</span>
      </div>
      <div class="table-wrap"><table class="data">
        <thead><tr><th>Sequence #</th><th>Phase</th><th>Job Name</th><th>Job Code</th></tr></thead>
        <tbody>${jobs.map((j) => `
          <tr>
            <td class="mono strong">${j.sequence_no}</td>
            <td>${badge(j.phase, j.phase === "EOD" ? "warn" : "ok")}</td>
            <td class="strong">${esc(j.job_name)}</td>
            <td class="mono muted">${esc(j.job_code || "—")}</td>
          </tr>`).join("") || `<tr><td colspan="4" class="muted">No jobs configured for this day type.</td></tr>`}</tbody>
      </table></div>
    </div>`;
}

async function detectDayType() {
  const chip = $("#day-type-chip");
  if (!chip || !state.batchDate) return;
  try {
    const out = await api(`${CMS}/jobs/day-type?business_date=${state.batchDate}`);
    chip.textContent = out.day_type.replace(/_/g, " ");
    chip.className = `badge ${out.day_type === "NORMAL" ? "" : "warn"}`;
    chip.title = JSON.stringify(out.evidence);
  } catch { chip.textContent = "—"; }
}

async function runBatch(kind) {
  const business_date = $("#batch-date") ? $("#batch-date").value : state.batchDate;
  const forced = $("#batch-type") ? $("#batch-type").value : "";
  const body = { business_date, day_type: forced || null };
  const path = kind === "eod" ? "run-eod" : kind === "sod" ? "run-sod" : "run-day";
  const out = await api(`${CMS}/jobs/${path}`, { method: "POST", body });
  const run = out.day_run;
  const failed = (run.jobs || []).find((j) => j.status === "FAILED");
  toast(failed ? `Batch failed at ${failed.job_code}` : `Batch ${run.status.toLowerCase()}.`,
        failed ? "error" : "ok");
  showModal(`Day run ${run.business_date} · ${run.status}`, run);
  state.batchDate = business_date;
  await renderBatch();
}

document.addEventListener("click", async (e) => {
  const run = e.target.closest("[data-dayrun]");
  if (run) {
    const detail = await api(`${CMS}/jobs/day-runs/${run.dataset.dayrun}`);
    showModal(`Day run ${detail.business_date}`, detail);
    return;
  }
  const action = e.target.closest("[data-action]");
  if (!action) return;
  try {
    if (action.dataset.action === "run-eod") await runBatch("eod");
    if (action.dataset.action === "run-sod") await runBatch("sod");
    if (action.dataset.action === "run-day") await runBatch("day");
  } catch (err) {
    toast(`${err.code}: ${err.message}`, "error");
  }
});

/* ---------------- service requests ---------------- */

async function loadRequests() {
  try {
    const [queue, summary] = await Promise.all([
      api(`${CRM}/service-requests?limit=500`),
      api(`${CRM}/service-requests/summary`)]);
    state.requests = queue.items || [];
    state.requestSummary = summary;
    if (!state.teamNames) {
      const teams = await api(`${CMS}/teams`).catch(() => ({ items: [] }));
      state.teamNames = Object.fromEntries((teams.items || []).map(
        (t) => [t.team_id, t.team_code]));
    }
    renderRequests(summary);
  } catch (e) { toast(e.message, "error"); }
}

function renderRequestRows() {
  const tbody = $("#sr-tbody");
  const countEl = $("#sr-count");
  if (!tbody) return;
  const q = (state.srSearch || "").trim().toLowerCase();
  const statusF = state.requestFilter || "ALL";
  const catF = state.srCategoryFilter || "ALL";
  const typeF = state.srTypeFilter || "ALL";
  const wfF = state.srWorkflowFilter || "ALL";
  const resF = state.srResolutionFilter || "ALL";

  const filtered = (state.requests || []).filter((r) => {
    if (statusF !== "ALL" && r.status !== statusF) return false;
    if (catF !== "ALL" && r.category !== catF) return false;
    if (typeF !== "ALL" && r.type !== typeF) return false;
    if (wfF !== "ALL" && (r.workflow_type || "") !== wfF) return false;
    const remarks = (r.resolution_reason || r.resolution || "").trim();
    if (resF === "HAS_REMARKS" && !remarks) return false;
    if (resF === "NO_REMARKS" && remarks) return false;
    if (q) {
      const hay = [
        String(r.number || ""), r.service_request_id, String(r.account_number || ""),
        r.account_id || "", r.type, shortRequestType(r.type), r.category,
        r.status, r.workflow_type || "", r.subject || "", r.description || "",
        remarks, r.created_by || "",
      ].join(" ").toLowerCase();
      if (!q.split(/\s+/).every((tok) => hay.includes(tok))) return false;
    }
    return true;
  });

  if (countEl) countEl.textContent = `${filtered.length} of ${(state.requests || []).length}`;
  tbody.innerHTML = filtered.map((r) => `
    <tr data-request="${esc(r.service_request_id)}" style="cursor:pointer">
      <td class="mono strong">${r.number ? `#${r.number}` : esc(r.service_request_id)}<br><span class="muted" style="font-size:11px">${esc(r.service_request_id.slice(0, 14))}…</span></td>
      <td class="mono muted">${r.account_number ? `#${r.account_number}` : esc(r.account_id ? r.account_id.slice(0, 14) + "…" : "—")}</td>
      <td>${esc(shortRequestType(r.type))}<br><span class="muted">${esc(humanize(r.category))}</span></td>
      <td>${badge(r.workflow_type || "—", r.workflow_type === "STP" ? "ok" : "warn")}</td>
      <td>${esc(humanize(state.teamNames?.[r.assigned_team_id] || "—"))}</td>
      <td>${badge(r.status)}</td>
      <td class="muted">${esc(r.resolution_reason || r.resolution || "—")}</td>
      <td>${shortDateTime(r.sla_due_at)}</td></tr>`).join("")
    || `<tr><td colspan="8" class="muted">No service requests match your search and filters.</td></tr>`;
}

function renderRequests(summary) {
  const all = state.requests || [];
  const distinctTypes = Array.from(new Set(all.map((r) => r.type).filter(Boolean))).sort();
  const statuses = ["ALL", "OPEN", "PENDING_APPROVAL", "PENDING_CUSTOMER", "IN_PROGRESS", "RESOLVED", "REJECTED", "CANCELLED"];

  $("#requests-body").innerHTML = `
    <div class="grid grid-4" style="margin-bottom:16px">
      <div class="stat"><div class="stat-label">Total</div><div class="stat-value">${summary.total}</div></div>
      <div class="stat"><div class="stat-label">Awaiting approval</div><div class="stat-value">${summary.by_status.PENDING_APPROVAL || 0}</div></div>
      <div class="stat"><div class="stat-label">Open</div><div class="stat-value">${summary.by_status.OPEN || 0}</div></div>
      <div class="stat"><div class="stat-label">SLA breached</div><div class="stat-value">${summary.sla_breached}</div></div>
    </div>

    <div class="card" style="margin-bottom:16px">
      <div class="filter-bar" style="margin-bottom:0">
        <input id="sr-search" class="search-input" type="search" value="${esc(state.srSearch || "")}"
          placeholder="Type to search SR #, Account #, type, category, status, or remarks…" autocomplete="off" />
        <select id="sr-filter-cat" class="filter-select" title="Issue Category">
          <option value="ALL" ${(state.srCategoryFilter || "ALL") === "ALL" ? "selected" : ""}>All Categories</option>
          <option value="QUERY" ${state.srCategoryFilter === "QUERY" ? "selected" : ""}>Query</option>
          <option value="REQUEST" ${state.srCategoryFilter === "REQUEST" ? "selected" : ""}>Request</option>
          <option value="COMPLAINT" ${state.srCategoryFilter === "COMPLAINT" ? "selected" : ""}>Complaint</option>
        </select>
        <select id="sr-filter-type" class="filter-select" title="Request Type">
          <option value="ALL">All Types</option>
          ${distinctTypes.map((t) => `<option value="${esc(t)}" ${state.srTypeFilter === t ? "selected" : ""}>${esc(shortRequestType(t))}</option>`).join("")}
        </select>
        <select id="sr-filter-status" class="filter-select" title="Status">
          ${statuses.map((st) => `<option value="${st}" ${(state.requestFilter || "ALL") === st ? "selected" : ""}>${st === "ALL" ? "All Statuses" : esc(humanize(st))}</option>`).join("")}
        </select>
        <select id="sr-filter-wf" class="filter-select" title="Workflow">
          <option value="ALL" ${(state.srWorkflowFilter || "ALL") === "ALL" ? "selected" : ""}>All Workflows</option>
          <option value="STP" ${state.srWorkflowFilter === "STP" ? "selected" : ""}>STP</option>
          <option value="NSTP" ${state.srWorkflowFilter === "NSTP" ? "selected" : ""}>NSTP</option>
        </select>
        <select id="sr-filter-res" class="filter-select" title="Resolution / Remarks">
          <option value="ALL" ${(state.srResolutionFilter || "ALL") === "ALL" ? "selected" : ""}>All Remarks</option>
          <option value="HAS_REMARKS" ${state.srResolutionFilter === "HAS_REMARKS" ? "selected" : ""}>With Remarks</option>
          <option value="NO_REMARKS" ${state.srResolutionFilter === "NO_REMARKS" ? "selected" : ""}>No Remarks</option>
        </select>
        <button class="btn btn-secondary btn-sm" type="button" data-action="new-request">+ Raise Request</button>
      </div>
    </div>

    <div class="card" style="padding:0">
      <div class="card-head" style="padding:14px 16px 10px;margin:0;border-bottom:1px solid var(--line)">
        <h2>Service Requests Register</h2>
        <span class="muted mono" id="sr-count"></span>
      </div>
      <div class="table-wrap"><table class="data">
        <thead><tr><th>Service Request ID</th><th>Account</th><th>Type</th><th>Workflow</th><th>Team</th><th>Status</th><th>Remarks</th><th>SLA due</th></tr></thead>
        <tbody id="sr-tbody"></tbody>
      </table></div>
    </div>`;
  renderRequestRows();
}

document.addEventListener("click", async (e) => {
  const filter = e.target.closest("[data-filter]");
  if (filter) {
    state.requestFilter = filter.dataset.filter;
    renderRequests(await api(`${CRM}/service-requests/summary`));
    return;
  }
  if (e.target.closest("[data-sr-back]")) {
    state.selectedRequestId = null;
    await loadRequests();
    return;
  }
  const row = e.target.closest("[data-request]");
  if (row) await openRequest(row.dataset.request);
});

async function openRequest(requestId) {
  state.selectedRequestId = requestId;
  if (state.view !== "requests" && typeof setView === "function") {
    state._openingRequest = true;
    setView("requests");
    state._openingRequest = false;
  }
  const data = await api(`${CRM}/service-requests/${requestId}`);
  const r = data.request;
  const terminal = ["RESOLVED", "REJECTED", "CANCELLED"].includes(r.status);
  const srAlias = r.alias || (r.number ? `SR-${r.number}` : r.service_request_id);
  const issueLabel = r.catalogue_name || shortRequestType(r.type);
  const issueCode = r.catalogue_code || r.type || "—";
  const acctNum = r.account_number ? `#${r.account_number}` : (r.account_id || "—");
  $("#requests-body").innerHTML = `
    <div class="ops-bar" style="margin-bottom:14px">
      <button class="btn btn-secondary btn-sm" type="button" data-sr-back="1">&#8592; Back to Service Requests</button>
      <div class="btn-row">
        ${badge(r.status)}
        ${badge(r.workflow_type || "—", r.workflow_type === "STP" ? "ok" : "warn")}
        ${r.account_id ? `<button class="btn btn-secondary btn-sm" type="button" data-open-acct="${esc(r.account_id)}">Open Account ${esc(acctNum)} →</button>` : ""}
      </div>
    </div>

    <div class="card" style="margin-bottom:16px">
      <div class="card-head">
        <div>
          <h2>${esc(srAlias)} · ${esc(issueLabel)}</h2>
          <p class="hint">${esc(r.catalogue_description || r.subject || "")}</p>
        </div>
        <span class="mono muted">${esc(issueCode)}</span>
      </div>
      <div class="grid grid-4" style="gap:10px;margin-top:8px">
        <div class="kv"><span class="k">Service Request</span><span class="v mono strong">${esc(srAlias)}</span></div>
        <div class="kv"><span class="k">Account Executed On</span><span class="v mono">${r.account_id ? `<a href="#/support/${esc(r.account_id)}" class="entity-link" data-open-acct="${esc(r.account_id)}">${esc(acctNum)}</a>` : esc(acctNum)}${r.customer_name ? `<br><span class="muted" style="font-size:11.5px;font-family:var(--sans)">${r.account_id ? `<a href="#/support/${esc(r.account_id)}" class="entity-link" data-open-acct="${esc(r.account_id)}">${esc(r.customer_name)}</a>` : esc(r.customer_name)}${r.customer_mobile ? ` · ${esc(r.customer_mobile)}` : ""}</span>` : ""}${r.program_name ? `<br><span class="muted" style="font-size:11px;font-family:var(--sans)"><a href="#/programs" class="entity-link" data-open-program="1">${esc(r.program_name)}</a></span>` : ""}</span></div>
        <div class="kv"><span class="k">Specific Issue Type</span><span class="v strong">${esc(issueLabel)}<br><span class="muted mono" style="font-size:11px">${esc(issueCode)}</span></span></div>
        <div class="kv"><span class="k">Category</span><span class="v">${badge(humanize(r.category))}</span></div>
        <div class="kv"><span class="k">Workflow</span><span class="v">${esc(humanize(r.workflow_type || "—"))}</span></div>
        <div class="kv"><span class="k">Status</span><span class="v">${badge(r.status)}</span></div>
        <div class="kv"><span class="k">Priority &amp; Channel</span><span class="v">${esc(humanize(r.priority))} · ${esc(humanize(r.channel))}</span></div>
        <div class="kv"><span class="k">Assigned Team</span><span class="v">${esc(humanize(state.teamNames?.[r.assigned_team_id] || "—"))}</span></div>
        <div class="kv"><span class="k">Raised By</span><span class="v mono">${r.created_by && (r.created_by.startsWith("adk.") || r.created_by.startsWith("outbound.")) ? `<a href="#" class="entity-link" data-open-agent="${esc(r.created_by)}">${esc(r.created_by)}</a>` : esc(r.created_by || "—")}</span></div>
        <div class="kv"><span class="k">Created At</span><span class="v">${shortDateTime(r.created_at)}</span></div>
        <div class="kv"><span class="k">SLA Due</span><span class="v">${shortDateTime(r.sla_due_at)}</span></div>
        <div class="kv"><span class="k">Remarks / Resolution</span><span class="v">${esc(r.resolution_reason || r.resolution || "—")}</span></div>
      </div>
      ${r.description ? `<div class="kv" style="margin-top:12px"><span class="k">Issue Details / Description</span><span class="v">${esc(r.description)}</span></div>` : ""}
      ${r.parameters && Object.keys(r.parameters).length ? `<div style="margin-top:12px"><details class="unhold-expand" open><summary>Request Parameters</summary><div class="expand-body"><pre class="code-block">${esc(JSON.stringify(r.parameters, null, 2))}</pre></div></details></div>` : ""}
      ${r.response_payload && Object.keys(r.response_payload).length ? `<div style="margin-top:12px"><details class="unhold-expand" open><summary>Execution / Query Result Details</summary><div class="expand-body"><pre class="code-block">${esc(JSON.stringify(r.response_payload, null, 2))}</pre></div></details></div>` : ""}
    </div>

    <div class="grid grid-2">
      <div class="card">
        <div class="card-head"><h2>Timeline &amp; Notes</h2><span class="muted mono">${(data.notes || []).length}</span></div>
        <div class="list">${data.notes.length ? data.notes.map((n) => `
          <div class="list-row"><span class="k">${esc(n.note)}</span>
          <span class="v">${esc(n.author)} · ${shortDateTime(n.created_at)}</span></div>`).join("")
          : `<p class="hint">No notes yet.</p>`}</div>
      </div>
      <div class="card">
        <div class="card-head"><h2>Update Request</h2></div>
        ${terminal ? `<p class="hint">Closed requests are immutable.</p>` : `
          <form data-form="request-update" class="form-grid" data-request-id="${esc(r.service_request_id)}">
            <div class="field"><label>Next status</label>
              <select name="status">${["IN_PROGRESS", "PENDING_CUSTOMER", "PENDING_APPROVAL", "RESOLVED", "REJECTED", "CANCELLED"]
                .map((st) => `<option value="${st}" ${r.status === st ? "selected" : ""}>${esc(humanize(st))}</option>`).join("")}</select></div>
            <div class="field"><label>Assign to</label><input name="assigned_to" value="${esc(r.assigned_to || "")}" /></div>
            <div class="field full"><label>Remarks</label><textarea name="resolution" placeholder="Enter remarks…"></textarea></div>
            <div class="full"><button class="btn" type="submit">Update Request</button></div>
          </form>`}
      </div>
    </div>`;
}

/* ---------------- forms ---------------- */

document.addEventListener("submit", async (e) => {
  if (e.target.closest("#a360-search-form")) {
    e.preventDefault();
    const q = $("#a360-customer-search")?.value?.trim() || "";
    renderLanding(q);
    return;
  }
  const form = e.target.closest("form[data-form]");
  if (!form) return;
  const kind = form.dataset.form;
  if (kind && kind.startsWith("sim-")) return;
  e.preventDefault();
  const data = Object.fromEntries(new FormData(form).entries());
  const submit = form.querySelector('button[type="submit"]');
  if (submit) submit.disabled = true;

  try {
    if (kind === "authorise") {
      const out = await api(`${CMS}/accounts/${state.accountId}/authorisations`, {
        method: "POST",
        body: { amount_paise: rupeesToPaise(data.amount), channel: data.channel,
                merchant_name: data.merchant || null },
      });
      state.pendingAuthorisation = out.authorisation;
      $("#auth-panel").innerHTML = authPanel();
      toast("Authorised. No ledger entry posted.", "ok");
      showModal("Authorisation (no ledger effect)", out);
    }

    if (kind === "settle") {
      const body = data.amount
        ? { settled_amount_paise: rupeesToPaise(data.amount) } : {};
      const out = await api(`${CMS}/authorisations/${data.authorisation_id}/settle`, {
        method: "POST", body,
      });
      toast("Settled and posted to the ledger.", "ok");
      showModal("Settlement posted", out);
      state.pendingAuthorisation = null;
      await refresh();
    }

    if (kind === "refund") {
      const body = { reason: data.reason };
      if (data.amount) body.amount_paise = rupeesToPaise(data.amount);
      const out = await api(`${CMS}/settlements/${data.settlement_id}/refund`, {
        method: "POST", body,
      });
      toast("Refund recorded as a settlement and posted.", "ok");
      showModal("Refund posted", out);
      await refresh();
    }

    if (kind === "surplus-payout") {
      const out = await api(`${CMS}/accounts/${state.accountId}/surplus/payout`, {
        method: "POST",
        body: { amount_paise: rupeesToPaise(data.amount), reason: data.reason },
      });
      toast("Surplus refunded.", "ok");
      showModal("Surplus payout", out);
      await refresh();
    }

    if (kind === "limit") {
      const out = await api(`${CMS}/accounts/${state.accountId}/limits`, {
        method: "POST",
        body: { new_allocated_limit_paise: rupeesToPaise(data.amount), reason: data.reason },
      });
      toast("Limit updated.", "ok");
      showModal("Limit updated", out);
      await refresh();
    }

    if (kind === "statement") {
      const out = await api(`${CMS}/accounts/${state.accountId}/bills/run`, {
        method: "POST", body: { as_of: data.as_of },
      });
      toast(`Statement ${out.bill.bill_number} generated.`, "ok");
      showModal("Statement generated", out);
      await refresh();
    }

    if (kind === "payment") {
      const out = await api(`${CMS}/accounts/${state.accountId}/repayments`, {
        method: "POST",
        body: { amount_paise: rupeesToPaise(data.amount), channel: data.channel },
      });
      toast("Repayment received and allocated.", "ok");
      showModal("Repayment", out);
      await refresh();
    }

    if (kind === "fee") {
      const out = await api(`${CMS}/accounts/${state.accountId}/fees`, {
        method: "POST", body: { fee_code: data.fee_code,
                                base_amount_paise: rupeesToPaise(data.base || "0") },
      });
      toast("Fee posted.", "ok");
      showModal("Fee posted", out);
      await refresh();
    }

    if (kind === "waiver") {
      const out = await api(`${CMS}/fees/${data.fee_charge_id}/waive`, {
        method: "POST",
        body: { reason: data.reason, approved_by: data.approved_by,
                approval_ref: data.approval_ref || null },
      });
      toast("Waiver logged.", "ok");
      showModal("Waiver logged", out);
      await refresh();
    }

    if (kind === "interest-waiver") {
      const out = await api(`${CMS}/interest-entries/${data.entry_id}/waive`, {
        method: "POST",
        body: { reason: data.reason, approved_by: data.approved_by },
      });
      toast("Interest waiver logged.", "ok");
      showModal("Interest waiver", out);
      await refresh();
    }

    if (kind === "quote") {
      const out = await api(`${CMS}/accounts/${state.accountId}/loans/quotes`, {
        method: "POST",
        body: { entry_ids: [data.entry_id], tenure_months: Number(data.tenure) },
      });
      state.pendingQuote = out;
      $("#quote-panel").innerHTML = quotePanel();
      toast("Quote generated.", "ok");
    }

    if (kind === "convert") {
      const out = await api(`${CMS}/accounts/${state.accountId}/loans`, {
        method: "POST",
        body: { quote_id: state.pendingQuote.quote_id, consent_ref: data.consent_ref },
      });
      state.pendingQuote = null;
      toast("Loan converted.", "ok");
      showModal("Loan conversion", out);
      await refresh();
    }

    if (kind === "foreclosure") {
      const out = await api(`${CMS}/loans/${data.loan_id}/foreclosure-quotes`,
                            { method: "POST" });
      state.pendingForeclosure = out;
      $("#foreclosure-panel").innerHTML = foreclosurePanel();
      toast("Foreclosure quote generated.", "ok");
    }

    if (kind === "execute-foreclosure") {
      const out = await api(
        `${CMS}/foreclosures/${state.pendingForeclosure.loan_foreclosure_id}/execute`,
        { method: "POST", body: { consent_ref: data.consent_ref } });
      state.pendingForeclosure = null;
      toast("Foreclosure executed.", "ok");
      showModal("Foreclosure", out);
      await refresh();
    }

    if (kind === "apply-block") {
      const def = (state.blockDefinitions || []).find((d) => d.alias === data.alias);
      const isPerm = def?.type === "PERMANENT";
      const { confirmed } = await confirmDialog({
        title: isPerm ? "Confirm Permanent Block Code" : "Confirm Block Code Application",
        message: isPerm
          ? `Applying ${humanize(data.alias)} is PERMANENT and irrevocable. Are you sure you want to apply it?`
          : `Apply ${humanize(data.alias)} to this account?`,
        confirmLabel: "Apply Block Code",
        danger: isPerm,
      });
      if (!confirmed) return;
      const out = await api(`${CMS}/accounts/${state.accountId}/block-codes`, {
        method: "POST",
        body: { alias: data.alias, card_id: data.card_id || null, reason: data.reason,
                allow_permanent: data.allow_permanent === "on" },
      });
      toast("Block code applied.", "ok");
      showModal("Block code applied", out);
      await refresh();
    }

    if (kind === "request-update") {
      const id = form.dataset.requestId;
      await api(`${CRM}/service-requests/${id}`, {
        method: "PATCH",
        body: { status: data.status, assigned_to: data.assigned_to || null,
                resolution: data.resolution || null },
      });
      toast("Request updated.", "ok");
      await loadRequests();
      await openRequest(id);
    }

    if (kind === "new-request") {
      const out = await api(`${CRM}/service-requests`, {
        method: "POST",
        body: { customer_id: state.customer.customer_id, account_id: state.accountId,
                category: data.category, request_type: data.request_type,
                subject: data.subject, description: data.description || null,
                priority: data.priority, channel: "CRM" },
      });
      toast("Request raised.", "ok");
      showModal("Service request created", out);
      await refresh();
    }
  } catch (err) {
    toast(`${err.code}: ${err.message}`, "error");
  } finally {
    if (submit) submit.disabled = false;
  }
});

/* ---------------- actions ---------------- */

document.addEventListener("click", async (e) => {
  const target = e.target.closest("[data-action]");
  if (!target) return;
  const action = target.dataset.action;

  try {
    if (action === "goto-blocks") setView("blocks");

    if (action === "settle-pending" && state.pendingAuthorisation) {
      const out = await api(
        `${CMS}/authorisations/${state.pendingAuthorisation.authorisation_id}/settle`,
        { method: "POST", body: {} });
      state.pendingAuthorisation = null;
      toast("Settled and posted.", "ok");
      showModal("Settlement posted", out);
      await refresh();
    }

    if (action === "waive-fee") {
      const out = await api(`${CMS}/fees/${target.dataset.fee}/waiver-eligibility`)
        .catch((err) => ({ eligible: false, reason: err.code, message: err.message }));
      if (!out.eligible) {
        toast(`Not permitted: ${out.reason}`, "error");
        showModal("Waiver refused by policy", out);
        return;
      }
      const { confirmed, remarks: reason } = await confirmDialog({
        title: "Confirm Fee Waiver",
        message: "This will waive the posted fee and reverse associated GST on the ledger.",
        confirmLabel: "Waive Fee",
        requireRemarks: true,
        remarksPlaceholder: "Enter waiver remarks…",
      });
      if (!confirmed) return;
      const result = await api(`${CMS}/fees/${target.dataset.fee}/waive`, {
        method: "POST",
        body: { reason, approved_by: "approver.one" },
      });
      toast("Waiver logged.", "ok");
      showModal("Waiver logged", result);
      await refresh();
    }

    if (action === "remove-block") {
      const { confirmed, remarks: reason } = await confirmDialog({
        title: "Remove Block Code",
        message: "Removing this temporary block code will lift its restrictions on the account or card immediately.",
        confirmLabel: "Remove Block",
        danger: true,
        requireRemarks: true,
        remarksPlaceholder: "Enter removal remarks…",
      });
      if (!confirmed) return;
      const out = await api(`${CMS}/applied-block-codes/${target.dataset.applied}`, {
        method: "DELETE", body: { reason, event: "BACKOFFICE" },
      });
      toast("Block code removed.", "ok");
      showModal("Block code removed", out);
      if (state.view === "blocks") renderBlocks();
      else await refresh();
    }

    if (action === "check-closure") {
      const out = await api(`${CMS}/accounts/${state.accountId}/closure-preconditions`);
      $("#closure-panel").innerHTML = out.can_close
        ? `<div class="notice"><strong>Ready to close</strong>No blockers remain.</div>`
        : `<div class="notice"><strong>${out.blockers.length} blocker(s)</strong>
             ${out.blockers.map((b) => `• ${esc(b.message)}${b.amount_paise ? ` (${money(b.amount_paise)})` : ""}`).join("<br>")}</div>`;
    }

    if (action === "close-account") {
      const { confirmed, remarks: reason } = await confirmDialog({
        title: "Confirm Account Closure",
        message: "Closing this account is irreversible once executed. Are you sure you want to proceed?",
        confirmLabel: "Close Account",
        danger: true,
        requireRemarks: true,
        remarksPlaceholder: "Enter closure remarks…",
      });
      if (!confirmed) return;
      const out = await api(`${CMS}/accounts/${state.accountId}/close`, {
        method: "POST", body: { reason },
      });
      toast("Account closed.", "ok");
      showModal("Account closed", out);
      await refresh();
    }

    if (action === "new-request") await showNewRequestForm();
  } catch (err) {
    toast(`${err.code}: ${err.message}`, "error");
  }
});

async function showNewRequestForm() {
  if (!state.customer) { toast("Select a customer first.", "error"); return; }
  const catalog = await api(`${CRM}/catalog`);
  const types = catalog.catalog;
  const defaultCat = "REQUEST";
  const renderOptions = (cat) => (types.find((t) => t.category === cat)?.types || [])
    .map((t) => `<option value="${esc(t)}">${esc(shortRequestType(t))}</option>`).join("");
  $("#modal-title").textContent = "Raise a service request";
  $("#modal-body").innerHTML = `
    <form data-form="new-request" class="form-grid">
      <div class="field"><label>Category</label>
        <select name="category" id="nr-category">${types.map((t) => `<option value="${esc(t.category)}" ${t.category === defaultCat ? "selected" : ""}>${esc(humanize(t.category))}</option>`).join("")}</select></div>
      <div class="field"><label>Type</label>
        <select name="request_type" id="nr-type">${renderOptions(defaultCat)}</select></div>
      <div class="field full"><label>Subject</label>
        <input name="subject" required maxlength="160" /></div>
      <div class="field full"><label>Description</label><textarea name="description"></textarea></div>
      <div class="field"><label>Priority</label>
        <select name="priority"><option>LOW</option><option selected>NORMAL</option><option>HIGH</option><option>URGENT</option></select></div>
      <div class="full"><button class="btn" type="submit">Create request</button></div>
    </form>`;
  $("#nr-category").addEventListener("change", (ev) => {
    $("#nr-type").innerHTML = renderOptions(ev.target.value);
  });
  $("#modal").hidden = false;
}

/* ---------------- misc ---------------- */

$("#last-op-chip")?.addEventListener("click", async () => {
  const opId = $("#last-op-chip")?.dataset.opId;
  if (!opId) return;
  try {
    const out = await api(`${CMS}/operations/${opId}`);
    showModal(`Operation ${opId}`, out);
  } catch (e) { toast(e.message, "error"); }
});

$("#modal-close").addEventListener("click", () => { $("#modal").hidden = true; });
$("#modal").addEventListener("click", (e) => { if (e.target.id === "modal") $("#modal").hidden = true; });

async function refresh() {
  if (!state.accountId) return;
  await selectAccount(state.accountId);
}

async function loadRecent() {
  try {
    state.recent = (await api(`${CRM}/recent-accounts`)).items || [];
  } catch (e) { state.recent = []; }
  return state.recent;
}

function recentStrip() {
  const items = state.recent || [];
  if (!items.length) return "";
  return `<div class="recent-strip" aria-label="Recently viewed accounts">
    <span class="recent-label">Recent</span>
    ${items.map((r) => `<button class="recent-chip" data-open-record="${esc(r.customer_id)}"
      data-open-account="${esc(r.account_id)}" title="${esc(r.customer_name || "")}">
      <span class="rc-num">#${esc(String(r.number))}</span>
      <span class="rc-name">${esc((r.customer_name || "").split(" ")[0])}</span></button>`).join("")}
  </div>`;
}

function _dedupCustomers(list) {
  const byRel = new Map();
  for (const c of list || []) {
    const key = c.mobile || c.customer_id;
    if (!byRel.has(key)) {
      byRel.set(key, { ...c, all_accounts: [...(c.accounts || [])], program_ids: [c.program_id] });
    } else {
      const existing = byRel.get(key);
      existing.all_accounts.push(...(c.accounts || []));
      if (!existing.program_ids.includes(c.program_id)) existing.program_ids.push(c.program_id);
    }
  }
  return Array.from(byRel.values());
}

function renderLandingRows() {
  const tbody = $("#a360-cust-tbody");
  const countEl = $("#a360-cust-count");
  if (!tbody) return;
  const q = (state.lastSearchQuery || "").trim().toLowerCase();
  const allUnique = _dedupCustomers(state.directory || []);
  const uniqueCustomers = !q ? allUnique : allUnique.filter((c) => {
    const hay = [
      c.name, c.mobile, c.cif, c.email, String(c.number || ""),
      ...(c.all_accounts || []).map((a) => String(a.number || "")),
    ].join(" ").toLowerCase();
    return q.split(/\s+/).every((tok) => hay.includes(tok));
  });
  if (countEl) countEl.textContent = `${uniqueCustomers.length} found`;

  tbody.innerHTML = uniqueCustomers.map((c) => {
    const isExpanded = state.expandedCustomerId === c.customer_id;
    const prof = isExpanded ? state.expandedProfiles?.[c.customer_id] : null;
    const accts = prof?.accounts || [];
    const mainRow = `
      <tr class="row-link" data-customer-row="${esc(c.customer_id)}">
        <td class="mono strong">#${esc(String(c.number))}</td>
        <td class="mono">${esc(c.cif)}</td>
        <td class="strong">${esc(c.name)}</td>
        <td class="mono">${esc(c.mobile)}</td>
        <td class="muted">${esc(c.email || "—")}</td>
        <td><span class="badge brand">${c.all_accounts.length} account${c.all_accounts.length === 1 ? "" : "s"}</span></td>
        <td>${badge(c.status)}</td>
        <td><button class="btn btn-secondary btn-sm" type="button" data-customer-row="${esc(c.customer_id)}">
          ${isExpanded ? "Collapse &#9652;" : "Select Account &#9662;"}</button></td>
      </tr>`;
    if (!isExpanded) return mainRow;
    const expandRow = `
      <tr class="expand-row"><td colspan="8">
        <div class="expand-panel">
          <div style="display:flex;align-items:center;justify-content:space-between;gap:12px">
            <strong style="font-size:13px">Accounts for ${esc(c.name)}</strong>
            <span class="muted mono" style="font-size:11.5px">${accts.length} account${accts.length === 1 ? "" : "s"}</span>
          </div>
          <div class="expand-acct-grid">
            ${accts.map((a) => `
              <div class="expand-acct-card" role="button" tabindex="0" data-pick-account="${esc(a.account_id)}">
                <div style="display:flex;align-items:flex-start;justify-content:space-between;gap:8px">
                  <div>
                    <div class="strong" style="font-size:14.5px;color:var(--brand)">${esc(a.program_name || a.program_id)}</div>
                    <div class="muted mono" style="font-size:11.5px;margin-top:2px">Account #${esc(String(a.account_number ?? "—"))} · ${esc(humanize(a.product_type || a.bill_type))}</div>
                  </div>
                  ${badge(a.account_status)}
                </div>
                <div class="grid grid-3" style="gap:8px">
                  <div class="kv"><span class="k">Limit</span><span class="v mono">${money(a.total_limit_paise)}</span></div>
                  <div class="kv"><span class="k">Open to Buy</span><span class="v mono">${money(a.open_to_buy_paise)}</span></div>
                  <div class="kv"><span class="k">Outstanding</span><span class="v mono strong">${money(a.balance?.total_outstanding_paise)}</span></div>
                </div>
              </div>`).join("") || `<p class="hint">No accounts found for this customer.</p>`}
          </div>
        </div>
      </td></tr>`;
    return mainRow + expandRow;
  }).join("") || `<tr><td colspan="8" class="muted">No matching customers.</td></tr>`;
}

async function toggleExpandCustomer(customerId) {
  if (state.expandedCustomerId === customerId) {
    state.expandedCustomerId = null;
    renderLandingRows();
    return;
  }
  state.expandedCustomerId = customerId;
  state.expandedProfiles = state.expandedProfiles || {};
  if (!state.expandedProfiles[customerId]) {
    try {
      state.expandedProfiles[customerId] = await api(`${CMS}/customers/${customerId}/profile`);
    } catch (e) {
      toast(`${e.code || "ERROR"}: ${e.message}`, "error");
      state.expandedCustomerId = null;
      return;
    }
  }
  renderLandingRows();
}

async function renderLanding(searchQuery = "") {
  const body = $("#support-body");
  if (!body) return;
  state.lastSearchQuery = searchQuery;
  const directory = await api(`${CRM}/customers?limit=200`).catch(() => ({ items: [] }));
  state.directory = directory.items || [];

  body.innerHTML = `
    <div class="card" style="margin-bottom:16px">
      <div class="card-head">
        <div>
          <h2>Search Customer</h2>
          <p class="hint">Search by name, mobile, CIF, customer ID or account number.</p>
        </div>
      </div>
      <div class="filter-bar" style="margin:8px 0 0">
        <input id="a360-customer-search" class="search-input" type="search" value="${esc(searchQuery)}"
          placeholder="Type to search customer name, mobile, CIF, or #account ID…" autocomplete="off" />
      </div>
    </div>

    <div class="card">
      <div class="card-head"><h2>Customer Relationships</h2>
        <span class="muted mono" id="a360-cust-count"></span></div>
      <div class="table-wrap"><table class="data">
        <thead><tr><th>Customer ID</th><th>CIF</th><th>Name</th><th>Mobile</th><th>Email</th>
          <th>Accounts</th><th>Status</th><th>Action</th></tr></thead>
        <tbody id="a360-cust-tbody"></tbody>
      </table></div>
    </div>`;
  renderLandingRows();
}

async function boot() {
  try {
    await loadActorAccess();
    const programs = await api(`${CMS}/programs`);
    if (!programs.items.length) {
      toast("No program seeded. Run `python -m cms.seed --reset`.", "error");
      return;
    }
    setDashboard(state.dashboard || "crm");
    if (!state.customer) await renderLanding();
  } catch (e) {
    toast(`Console could not reach the CMS: ${e.message}`, "error");
  }
}

/* boot() is invoked by workbench.js once every script has loaded. */

/* ---------------- client-wide operations ---------------- */

function openOpsActionModal(action) {
  const accounts = state.opsAccounts || [];
  const acctOptions = accounts.map((a) =>
    `<option value="${esc(a.account_id)}">#${esc(a.account_number || "—")} · ${esc(a.customer_name)} · ${esc(a.program_name)} (${money(a.outstanding_paise)})</option>`
  ).join("");
  const feeCodes = [
    "ANNUAL_MEMBERSHIP_FEE", "JOINING_FEE", "CARD_REPLACEMENT_FEE",
    "CONVENIENCE_FEE", "FOREIGN_CURRENCY_MARKUP", "LATE_PAYMENT_CHARGE",
  ];
  if (action === "direct-settlement") {
    showHtmlModal("Create Direct Settlement", `
      <p class="hint" style="margin-bottom:12px">Authorise and settle directly onto any account ledger.</p>
      <form data-form="ops-direct-settlement" class="form-grid">
        <div class="field full"><label>Target Account</label><select name="account_id">${acctOptions}</select></div>
        <div class="field"><label>Amount (INR)</label><input name="amount" type="number" step="0.01" min="0.01" required /></div>
        <div class="field"><label>Channel</label><select name="channel"><option value="ECOM">ECOM</option><option value="POS">POS</option><option value="ATM">ATM</option><option value="UPI">UPI</option></select></div>
        <div class="field full"><label>Merchant / Description</label><input name="merchant" required placeholder="e.g. Amazon India" /></div>
        <div class="full"><button class="btn" type="submit">Post Direct Settlement</button></div>
      </form>`);
  } else if (action === "post-fee") {
    showHtmlModal("Post Fee or Charge", `
      <p class="hint" style="margin-bottom:12px">Post a fee or charge with automatic GST directly to any account.</p>
      <form data-form="ops-post-fee" class="form-grid">
        <div class="field full"><label>Target Account</label><select name="account_id">${acctOptions}</select></div>
        <div class="field"><label>Fee / Charge Type</label>
          <select name="fee_code">${feeCodes.map((fc) => `<option value="${fc}">${esc(humanize(fc))}</option>`).join("")}</select></div>
        <div class="field"><label>Base Amount (INR, if % / slab)</label><input name="base_amount" type="number" step="0.01" min="0" value="0" /></div>
        <div class="full"><button class="btn" type="submit">Post Fee / Charge</button></div>
      </form>`);
  } else if (action === "repayment") {
    showHtmlModal("Record Repayment", `
      <p class="hint" style="margin-bottom:12px">Receive and apportion repayment on any account.</p>
      <form data-form="ops-repayment" class="form-grid">
        <div class="field full"><label>Target Account</label><select name="account_id">${acctOptions}</select></div>
        <div class="field"><label>Amount (INR)</label><input name="amount" type="number" step="0.01" min="0.01" required /></div>
        <div class="field"><label>Channel</label><select name="channel"><option value="NEFT">NEFT</option><option value="IMPS">IMPS</option><option value="UPI">UPI</option><option value="PG">PG</option></select></div>
        <div class="full"><button class="btn" type="submit">Record Repayment</button></div>
      </form>`);
  } else if (action === "bank-close") {
    showHtmlModal("Bank Account Closure / Write-Off", `
      <p class="hint" style="margin-bottom:12px">Directly close a zero-balance account or execute a bank write-off.</p>
      <form data-form="ops-bank-close" class="form-grid">
        <div class="field full"><label>Target Account</label><select name="account_id">${acctOptions}</select></div>
        <div class="field"><label>Action</label>
          <select name="mode"><option value="close">Bank Account Closure</option><option value="writeoff">Account Write-Off</option></select></div>
        <div class="field"><label>Remarks</label><input name="reason" required placeholder="Bank policy closure / 180+ DPD" /></div>
        <div class="full"><button class="btn btn-danger" type="submit">Execute Action</button></div>
      </form>`);
  }
}

function renderOpsPendingRows() {
  const tbody = $("#ops-sr-tbody");
  const countEl = $("#ops-sr-count");
  if (!tbody) return;
  const q = (state.opsSearch || "").trim().toLowerCase();
  const catF = state.opsCatFilter || "ALL";
  const typeF = state.opsTypeFilter || "ALL";
  const actorF = state.opsActorFilter || "ALL";
  const all = state.opsPending || [];

  const filtered = all.filter((r) => {
    if (catF !== "ALL" && r.category !== catF) return false;
    if (typeF !== "ALL" && r.type !== typeF) return false;
    if (actorF !== "ALL" && r.created_by !== actorF) return false;
    if (q) {
      const hay = [
        String(r.number || ""), r.service_request_id, String(r.account_number || ""),
        r.account_id || "", r.type, shortRequestType(r.type), r.category,
        r.created_by || "", r.description || "", JSON.stringify(r.parameters || {}),
      ].join(" ").toLowerCase();
      if (!q.split(/\s+/).every((tok) => hay.includes(tok))) return false;
    }
    return true;
  });

  if (countEl) countEl.textContent = `${filtered.length} of ${all.length} awaiting action`;
  tbody.innerHTML = filtered.map((r) => `
    <tr class="row-link" data-ops-sr-open="${esc(r.service_request_id)}">
      <td><div class="mono strong" style="color:var(--brand)">${r.number ? `#${esc(r.number)}` : esc(r.service_request_id)}</div>
        <div class="muted mono" style="font-size:11px">${esc(r.service_request_id.slice(0, 14))}…</div></td>
      <td><div class="mono strong">${r.account_number ? `#${esc(r.account_number)}` : "—"}</div>
        <div class="muted mono" style="font-size:11px">${esc(r.account_id ? r.account_id.slice(0, 14) + "…" : "—")}</div></td>
      <td>${esc(shortRequestType(r.type))}<div class="muted" style="font-size:11px">${esc(humanize(r.category))}</div></td>
      <td>${esc(r.created_by)}</td>
      <td class="mono muted" style="max-width:220px;overflow:hidden;text-overflow:ellipsis">${esc(JSON.stringify(r.parameters || {}))}</td>
      <td>${canFeature("operations", "approve_nstp") ? `<div class="btn-row">
        <button class="btn btn-sm" data-ops-approve="${esc(r.service_request_id)}">Approve &amp; Execute</button>
        <button class="btn btn-danger btn-sm" data-ops-reject="${esc(r.service_request_id)}">Reject</button>
      </div>` : `<span class="muted">Read only</span>`}</td>
    </tr>`).join("") || `<tr><td colspan="6" class="muted">No matching NSTP requests awaiting approval.</td></tr>`;
}

async function openOpsRequestDetail(requestId) {
  const host = $("#ops-body");
  if (!host) return;
  try {
    const data = await api(`${CRM}/service-requests/${requestId}`);
    const r = data.request;
    const canAct = canFeature("operations", "approve_nstp") && !["RESOLVED", "REJECTED", "CANCELLED"].includes(r.status);
    host.innerHTML = `
      <div class="ops-bar" style="margin-bottom:14px">
        <button class="btn btn-secondary btn-sm" type="button" data-ops-sr-back="1">&#8592; Back to Operations</button>
        <div class="btn-row">
          ${badge(r.status)}
          ${canAct ? `
            <button class="btn btn-sm" data-ops-approve="${esc(r.service_request_id)}">Approve &amp; Execute</button>
            <button class="btn btn-danger btn-sm" data-ops-reject="${esc(r.service_request_id)}">Reject</button>` : ""}
        </div>
      </div>
      <div class="card" style="margin-bottom:16px">
        <div class="card-head">
          <div>
            <h2>Service Request ${r.number ? `#${esc(String(r.number))}` : ""} · ${esc(shortRequestType(r.type))}</h2>
            <p class="hint">${esc(r.subject || "")}</p>
          </div>
          <span class="mono muted">${esc(r.service_request_id)}</span>
        </div>
        <div class="grid grid-4" style="margin-top:8px">
          <div class="kv"><span class="k">Service Request ID</span><span class="v mono">${r.number ? `#${esc(String(r.number))}` : esc(r.service_request_id)}</span></div>
          <div class="kv"><span class="k">Category</span><span class="v">${esc(humanize(r.category))}</span></div>
          <div class="kv"><span class="k">Type</span><span class="v">${esc(shortRequestType(r.type))}</span></div>
          <div class="kv"><span class="k">Workflow</span><span class="v">${esc(humanize(r.workflow_type || "—"))}</span></div>
          <div class="kv"><span class="k">Status</span><span class="v">${esc(humanize(r.status))}</span></div>
          <div class="kv"><span class="k">Raised By</span><span class="v mono">${r.created_by && (r.created_by.startsWith("adk.") || r.created_by.startsWith("outbound.")) ? `<a href="#" class="entity-link" data-open-agent="${esc(r.created_by)}">${esc(r.created_by)}</a>` : esc(r.created_by || "—")}</span></div>
          <div class="kv"><span class="k">Created At</span><span class="v">${shortDateTime(r.created_at)}</span></div>
          <div class="kv"><span class="k">SLA Due</span><span class="v">${shortDateTime(r.sla_due_at)}</span></div>
        </div>
        ${r.description ? `<div class="kv" style="margin-top:12px"><span class="k">Description</span><span class="v">${esc(r.description)}</span></div>` : ""}
        ${r.parameters ? `<div style="margin-top:12px"><details class="unhold-expand" open><summary>Request Parameters</summary><div class="expand-body"><pre class="code-block">${esc(JSON.stringify(r.parameters, null, 2))}</pre></div></details></div>` : ""}
      </div>
      <div class="card">
        <div class="card-head"><h2>Timeline &amp; Notes</h2><span class="muted mono">${(data.notes || []).length}</span></div>
        <div class="list">${data.notes.length ? data.notes.map((n) => `
          <div class="list-row"><span class="k">${esc(n.note)}</span>
          <span class="v">${esc(n.author)} · ${shortDateTime(n.created_at)}</span></div>`).join("")
          : `<p class="hint">No notes yet.</p>`}</div>
      </div>`;
  } catch (e) { toast(`${e.code || "ERROR"}: ${e.message}`, "error"); }
}

async function renderOperations() {
  const host = $("#ops-body");
  const slot = $("#ops-actions-slot");
  if (!host) return;
  if (!canModule("operations")) {
    if (slot) slot.innerHTML = "";
    host.innerHTML = `<div class="card"><p class="hint">Operations module is disabled for ${esc(currentActor())}.</p></div>`;
    return;
  }

  // Build top-right grouped action button
  const menuItems = [];
  if (canFeature("operations", "create_settlement")) {
    menuItems.push(`<button class="dropdown-item" data-ops-modal="direct-settlement">Create Direct Settlement</button>`);
  }
  if (canFeature("operations", "post_fee")) {
    menuItems.push(`<button class="dropdown-item" data-ops-modal="post-fee">Post Fee or Charge</button>`);
  }
  if (canFeature("operations", "record_repayment")) {
    menuItems.push(`<button class="dropdown-item" data-ops-modal="repayment">Record Repayment</button>`);
  }
  if (canFeature("operations", "bank_closure")) {
    menuItems.push(`<button class="dropdown-item danger" data-ops-modal="bank-close">Bank Account Closure / Write-Off</button>`);
  }
  if (slot) {
    slot.innerHTML = menuItems.length ? `
      <div class="dropdown" id="ops-actions-dropdown">
        <button class="btn" type="button" data-dropdown-toggle="ops-actions-menu">+ Back-Office Actions &#9662;</button>
        <div class="dropdown-menu" id="ops-actions-menu" hidden>${menuItems.join("")}</div>
      </div>` : "";
  }

  host.innerHTML = `<div class="card"><p class="hint">Loading client-wide operations…</p></div>`;
  try {
    const [acctData, pendingSr, disputesData, programsData] = await Promise.all([
      api(`${CMS}/admin/accounts`),
      api(`${CRM}/service-requests?status=PENDING_APPROVAL&limit=200`),
      api(`${CMS}/admin/disputes?status=OPEN`),
      api(`${CMS}/programs`),
    ]);
    const accounts = acctData.items || [];
    state.opsAccounts = accounts;
    const pending = pendingSr.items || [];
    state.opsPending = pending;
    const disputes = disputesData.items || [];
    const distinctTypes = Array.from(new Set(pending.map((r) => r.type).filter(Boolean))).sort();
    const distinctActors = Array.from(new Set(pending.map((r) => r.created_by).filter(Boolean))).sort();

    host.innerHTML = `
      <div class="grid grid-4" style="margin-bottom:16px">
        <div class="stat"><div class="stat-label">Active Accounts</div><div class="stat-value">${accounts.length}</div></div>
        <div class="stat"><div class="stat-label">Pending NSTP Approvals</div><div class="stat-value">${pending.length}</div></div>
        <div class="stat"><div class="stat-label">Open Chargebacks</div><div class="stat-value">${disputes.length}</div></div>
        <div class="stat"><div class="stat-label">Programs</div><div class="stat-value">${(programsData.items || []).length}</div></div>
      </div>

      ${canFeature("operations", "view_queue") ? `
      <div class="card" style="margin-bottom:16px">
        <div class="card-head"><h2>Pending NSTP Approvals</h2><span class="muted mono" id="ops-sr-count"></span></div>
        <div class="filter-bar">
          <input id="ops-sr-search" class="search-input" type="search" value="${esc(state.opsSearch || "")}"
            placeholder="Type to search SR #, Account #, request type, actor, or parameters…" autocomplete="off" />
          <select id="ops-filter-cat" class="filter-select" title="Issue Category">
            <option value="ALL" ${(state.opsCatFilter || "ALL") === "ALL" ? "selected" : ""}>All Categories</option>
            <option value="QUERY" ${state.opsCatFilter === "QUERY" ? "selected" : ""}>Query</option>
            <option value="REQUEST" ${state.opsCatFilter === "REQUEST" ? "selected" : ""}>Request</option>
            <option value="COMPLAINT" ${state.opsCatFilter === "COMPLAINT" ? "selected" : ""}>Complaint</option>
          </select>
          <select id="ops-filter-type" class="filter-select" title="Request Type">
            <option value="ALL">All Types</option>
            ${distinctTypes.map((t) => `<option value="${esc(t)}" ${state.opsTypeFilter === t ? "selected" : ""}>${esc(shortRequestType(t))}</option>`).join("")}
          </select>
          <select id="ops-filter-actor" class="filter-select" title="Raised By">
            <option value="ALL">All Actors</option>
            ${distinctActors.map((a) => `<option value="${esc(a)}" ${state.opsActorFilter === a ? "selected" : ""}>${esc(a)}</option>`).join("")}
          </select>
        </div>
        <div class="table-wrap"><table class="data">
          <thead><tr><th>Service Request ID</th><th>Account ID</th><th>Type</th><th>Raised By</th><th>Parameters</th><th>Action</th></tr></thead>
          <tbody id="ops-sr-tbody"></tbody>
        </table></div>
      </div>

      <div class="card" style="margin-bottom:16px">
        <div class="card-head"><h2>Open Chargebacks &amp; Stage Queue</h2><span class="muted mono">${disputes.length} open</span></div>
        ${disputes.length ? `<div class="table-wrap"><table class="data">
          <thead><tr><th>Dispute ID</th><th>Account ID</th><th class="num">Amount</th><th>Stage</th><th>Status</th><th>Actions</th></tr></thead>
          <tbody>${disputes.map((d) => `
            <tr>
              <td><div class="mono strong">${d.dispute_number ? `#${esc(d.dispute_number)}` : esc(d.dispute_id)}</div>
                <div class="muted mono" style="font-size:11px">${esc(d.dispute_id.slice(0, 14))}…</div></td>
              <td><div class="mono strong">${d.account_number ? `#${esc(d.account_number)}` : "—"}</div>
                <div class="muted mono" style="font-size:11px">${esc(d.account_id.slice(0, 14))}…</div></td>
              <td class="num">${money(d.amount_paise)}</td>
              <td>${badge(d.stage, "brand")}</td>
              <td>${badge(d.dispute_status || d.status)}</td>
              <td>${canFeature("operations", "manage_chargebacks") ? `<div class="btn-row">
                <button class="btn btn-secondary btn-sm" data-ops-dispute-advance="${esc(d.dispute_id)}">Next Stage</button>
                <button class="btn btn-secondary btn-sm" data-ops-dispute-pc="${esc(d.dispute_id)}">Provisional Credit</button>
                <button class="btn btn-sm" data-ops-dispute-resolve="${esc(d.dispute_id)}" data-liable="merchant">Merchant Liable</button>
                <button class="btn btn-danger btn-sm" data-ops-dispute-resolve="${esc(d.dispute_id)}" data-liable="customer">Customer Liable</button>
              </div>` : `<span class="muted">Read only</span>`}</td>
            </tr>`).join("")}</tbody>
        </table></div>` : `<p class="hint">No open chargebacks.</p>`}
      </div>` : ""}`;
    renderOpsPendingRows();
  } catch (e) {
    host.innerHTML = `<div class="card"><p class="hint">${esc(e.code || "ERROR")}: ${esc(e.message)}</p></div>`;
  }
}

/* ---------------- admin access control (Users, Roles, Teams) ---------------- */

function openUserModal(user = null) {
  const roles = state.adminRoles || [];
  const teams = state.adminTeams || [];
  const isEdit = Boolean(user);
  const mode = user?.team_id ? "TEAM" : "DIRECT_ROLE";
  showHtmlModal(isEdit ? `Edit User · ${user.full_name}` : "Add New User", `
    <form data-form="admin-user-save" class="form-grid">
      ${isEdit ? `<input type="hidden" name="access_user_id" value="${esc(user.access_user_id)}" />` : ""}
      <div class="field"><label>User Code</label>
        <input name="user_code" required value="${esc(user?.user_code || "")}" ${isEdit ? "readonly" : ""} placeholder="e.g. ops.analyst" /></div>
      <div class="field"><label>Full Name</label>
        <input name="full_name" required value="${esc(user?.full_name || "")}" placeholder="e.g. Priya Nair" /></div>
      <div class="field"><label>Email</label>
        <input name="email" type="email" value="${esc(user?.email || "")}" placeholder="priya@unhold.bank" /></div>
      ${isEdit ? `<div class="field"><label>Status</label>
        <select name="status">
          <option value="ACTIVE" ${user.status === "ACTIVE" ? "selected" : ""}>Active</option>
          <option value="DISABLED" ${user.status === "DISABLED" ? "selected" : ""}>Disabled</option>
        </select></div>` : `<div class="field"></div>`}
      <div class="field full">
        <label>Role Assignment Source</label>
        <select name="assignment_mode" id="user-assign-mode">
          <option value="DIRECT_ROLE" ${mode === "DIRECT_ROLE" ? "selected" : ""}>Direct Role (No Team)</option>
          <option value="TEAM" ${mode === "TEAM" ? "selected" : ""}>Team Membership (Inherits Team Role)</option>
        </select>
        <span class="hint" style="margin-top:4px">Users belonging to a team inherit the team's role and cannot have a direct role assigned.</span>
      </div>
      <div class="field full" id="user-role-wrap" ${mode === "TEAM" ? "hidden" : ""}>
        <label>Direct Role</label>
        <select name="direct_role_id">
          <option value="">— Select Role —</option>
          ${roles.map((r) => `<option value="${esc(r.role_id)}" ${user?.direct_role_id === r.role_id ? "selected" : ""}>${esc(r.role_name)} (${esc(humanize(r.role_code))})</option>`).join("")}
        </select>
      </div>
      <div class="field full" id="user-team-wrap" ${mode === "TEAM" ? "" : "hidden"}>
        <label>Team</label>
        <select name="team_id">
          <option value="">— Select Team —</option>
          ${teams.map((t) => `<option value="${esc(t.access_team_id)}" ${user?.team_id === t.access_team_id ? "selected" : ""}>${esc(t.team_name)} → ${esc(t.role_name || "No Role")}</option>`).join("")}
        </select>
      </div>
      <div class="full"><button class="btn" type="submit">${isEdit ? "Save User" : "Create User"}</button></div>
    </form>`);
}

function openRoleCreateModal() {
  showHtmlModal("Add New Role", `
    <form data-form="admin-role-create" class="form-grid">
      <div class="field"><label>Role Code</label><input name="role_code" required placeholder="e.g. AUDIT_LEAD" /></div>
      <div class="field"><label>Role Name</label><input name="role_name" required placeholder="e.g. Audit Lead" /></div>
      <div class="field full"><label>Description</label><input name="description" placeholder="Short description of this role's scope" /></div>
      <div class="full"><button class="btn" type="submit">Create Role &amp; Configure Permissions</button></div>
    </form>`);
}

function openTeamModal(team = null) {
  const roles = state.adminRoles || [];
  const users = state.adminUsers || [];
  const isEdit = Boolean(team);
  const memberIds = new Set(team?.member_ids || []);
  showHtmlModal(isEdit ? `Edit Team · ${team.team_name}` : "Add New Team", `
    <form data-form="admin-team-save" class="form-grid">
      ${isEdit ? `<input type="hidden" name="access_team_id" value="${esc(team.access_team_id)}" />` : ""}
      <div class="field"><label>Team Code</label>
        <input name="team_code" required value="${esc(team?.team_code || "")}" ${isEdit ? "readonly" : ""} placeholder="e.g. CHARGEBACK_DESK" /></div>
      <div class="field"><label>Team Name</label>
        <input name="team_name" required value="${esc(team?.team_name || "")}" placeholder="e.g. Chargeback Desk" /></div>
      <div class="field full"><label>Description</label>
        <input name="description" value="${esc(team?.description || "")}" placeholder="Shared role group description" /></div>
      <div class="field full"><label>Assigned Role</label>
        <select name="role_id" required>
          ${roles.map((r) => `<option value="${esc(r.role_id)}" ${team?.role_id === r.role_id ? "selected" : ""}>${esc(r.role_name)} (${esc(humanize(r.role_code))})</option>`).join("")}
        </select></div>
      <div class="field full">
        <label>Team Members</label>
        <span class="hint" style="margin-bottom:6px">All members share the team's role. Adding a user with a direct role clears their direct role automatically.</span>
        <div style="display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px;max-height:200px;overflow:auto;padding:8px;border:1px solid var(--line);border-radius:8px">
          ${users.map((u) => `
            <label style="display:flex;align-items:center;gap:8px;font-size:12.5px">
              <input type="checkbox" name="member_user_ids" value="${esc(u.access_user_id)}" ${memberIds.has(u.access_user_id) ? "checked" : ""} />
              <span><strong>${esc(u.full_name)}</strong> <span class="muted mono">(${esc(u.user_code)})</span></span>
            </label>`).join("")}
        </div>
      </div>
      <div class="full"><button class="btn" type="submit">${isEdit ? "Save Team" : "Create Team"}</button></div>
    </form>`);
}

async function renderAdmin() {
  const host = $("#admin-body");
  if (!host) return;
  if (!canFeature("admin", "manage_access")) {
    host.innerHTML = `<div class="card"><p class="hint">Access denied: switch Actor to <code>admin</code> to manage Users, Roles, and Teams.</p></div>`;
    return;
  }
  try {
    const data = await api(`${CMS}/admin/access`);
    state.adminUsers = data.items || [];
    state.adminRoles = data.roles || [];
    state.adminTeams = data.teams || [];
    state.adminModules = data.modules || [];
    state.adminDashboards = data.dashboards || [
      { key: "crm", label: "CRM Dashboard", description: "Account 360, Operations, Block Codes, Service Requests, and Access Control" },
      { key: "simulator", label: "Simulator Dashboard", description: "Book Simulator, Policies, and Batch & Events" },
      { key: "unhold", label: "Voice Agent Dashboard", description: "Voice Agents, Voice Sessions, and Voice Footprint" },
    ];
    state.adminTab = state.adminTab || "users";

    const tabsHtml = `
      <div class="tabs" style="margin-bottom:16px">
        <button class="tab ${state.adminTab === "users" ? "is-active" : ""}" data-admin-tab="users">Users (${state.adminUsers.length})</button>
        <button class="tab ${state.adminTab === "roles" ? "is-active" : ""}" data-admin-tab="roles">Roles (${state.adminRoles.length})</button>
        <button class="tab ${state.adminTab === "teams" ? "is-active" : ""}" data-admin-tab="teams">Teams (${state.adminTeams.length})</button>
      </div>`;

    if (state.adminTab === "users") {
      host.innerHTML = `${tabsHtml}
        <div class="card">
          <div class="card-head">
            <div>
              <h2>Users</h2>
              <p class="hint">A user has a team or a direct role, not both.</p>
            </div>
            <button class="btn" data-admin-add-user="1">+ Add User</button>
          </div>
          <div class="table-wrap"><table class="data">
            <thead><tr><th>User</th><th>User Code</th><th>Assignment</th><th>Effective Role</th><th>Status</th><th>Action</th></tr></thead>
            <tbody>${state.adminUsers.map((u) => `
              <tr>
                <td><strong>${esc(u.full_name)}</strong><div class="muted" style="font-size:11.5px">${esc(u.email || "—")}</div></td>
                <td class="mono">${esc(u.user_code)}</td>
                <td>${u.team_id
                  ? `${badge("Team", "brand")} <strong>${esc(u.team_name)}</strong>`
                  : u.direct_role_id
                    ? `${badge("Direct Role")} <strong>${esc(u.effective_role_name)}</strong>`
                    : `<span class="muted">Unassigned</span>`}</td>
                <td>${u.effective_role_name ? badge(u.effective_role_name, "ok") : `<span class="muted">None</span>`}</td>
                <td>${badge(u.status || "ACTIVE")}</td>
                <td><button class="btn btn-secondary btn-sm" data-admin-edit-user="${esc(u.access_user_id)}">Edit</button></td>
              </tr>`).join("")}</tbody>
          </table></div>
        </div>`;
    } else if (state.adminTab === "roles") {
      const editingRole = state.adminEditingRoleId
        ? state.adminRoles.find((r) => r.role_id === state.adminEditingRoleId)
        : null;

      if (!editingRole) {
        // Role List table (matching Users table layout)
        host.innerHTML = `${tabsHtml}
          <div class="card">
            <div class="card-head">
              <div>
                <h2>Roles</h2>
                <p class="hint">Select a role to edit its permissions.</p>
              </div>
              <button class="btn" data-admin-add-role="1">+ Add Role</button>
            </div>
            <div class="table-wrap"><table class="data">
              <thead><tr><th>Role Name</th><th>Role Code</th><th>Description</th><th>Dashboards Enabled</th><th>Modules</th><th>Action</th></tr></thead>
              <tbody>${state.adminRoles.map((r) => {
                const enabledMods = state.adminModules.filter((m) => r.permissions?.[m.key]?.enabled);
                const enabledDashes = state.adminDashboards.filter((d) =>
                  enabledMods.some((m) => (m.dashboard || "crm") === d.key)
                );
                return `<tr class="row-link" data-admin-role-open="${esc(r.role_id)}">
                  <td class="strong">${esc(r.role_name)}</td>
                  <td class="mono">${esc(humanize(r.role_code))}</td>
                  <td class="muted">${esc(r.description || "—")}</td>
                  <td>${enabledDashes.length
                    ? enabledDashes.map((d) => `<span class="badge brand" style="margin:2px">${esc(d.label.replace(" Dashboard", ""))}</span>`).join(" ")
                    : `<span class="muted">None</span>`}</td>
                  <td class="mono">${enabledMods.length} / ${state.adminModules.length}</td>
                  <td><button class="btn btn-secondary btn-sm" type="button" data-admin-role-open="${esc(r.role_id)}">Edit</button></td>
                </tr>`;
              }).join("") || `<tr><td colspan="6" class="muted">No roles configured.</td></tr>`}</tbody>
            </table></div>
          </div>`;
      } else {
        // Role Detail view: 3 Dashboards -> Module-wise assignment inside each dashboard
        host.innerHTML = `${tabsHtml}
          <div class="ops-bar" style="margin-bottom:14px">
            <button class="btn btn-secondary btn-sm" type="button" data-admin-role-back="1">&#8592; Back to Roles</button>
            <button class="btn" id="admin-save-role-btn" data-role-id="${esc(editingRole.role_id)}">Save Role</button>
          </div>
          <div class="card" style="margin-bottom:16px">
            <div class="card-head">
              <div>
                <h2>Role Details · ${esc(editingRole.role_name)}</h2>
                <p class="hint">Turn modules and features on for this role.</p>
              </div>
            </div>
            <div class="form-grid" style="max-width:720px;margin-top:8px">
              <div class="field"><label>Role Name</label><input id="role-edit-name" value="${esc(editingRole.role_name)}" /></div>
              <div class="field"><label>Role Code</label><input value="${esc(humanize(editingRole.role_code))}" readonly /></div>
              <div class="field full"><label>Description</label><input id="role-edit-desc" value="${esc(editingRole.description || "")}" /></div>
            </div>
          </div>
          <div id="admin-matrix">
            ${state.adminDashboards.map((dash) => {
              const dashMods = state.adminModules.filter((m) => (m.dashboard || "crm") === dash.key);
              const anyOn = dashMods.some((m) => editingRole.permissions?.[m.key]?.enabled);
              return `
              <div class="rbac-dash-card" data-dash-card="${esc(dash.key)}">
                <div class="rbac-dash-head">
                  <div>
                    <h2 style="margin:0">${esc(dash.label)}</h2>
                    <div class="hint" style="margin:2px 0 0">${esc(dash.description)}</div>
                  </div>
                  <label class="switch">
                    <input type="checkbox" data-rbac-dash="${esc(dash.key)}" ${anyOn ? "checked" : ""} />
                    <span>${anyOn ? "Dashboard On" : "Dashboard Off"}</span>
                  </label>
                </div>
                <div class="grid grid-2">
                  ${dashMods.map((m) => {
                    const mp = editingRole.permissions?.[m.key] || { enabled: false, features: {} };
                    return `<div class="rbac-module ${mp.enabled ? "" : "is-off"}" data-mod-card="${esc(m.key)}" data-mod-dash="${esc(dash.key)}">
                      <div class="card-head" style="margin-bottom:4px">
                        <div><strong>${esc(m.label)}</strong><div class="hint" style="margin:2px 0 0">${esc(m.description)}</div></div>
                        <label class="switch">
                          <input type="checkbox" data-rbac-mod="${esc(m.key)}" data-mod-dash="${esc(dash.key)}" ${mp.enabled ? "checked" : ""} />
                          <span>${mp.enabled ? "On" : "Off"}</span>
                        </label>
                      </div>
                      <div class="rbac-features">
                        ${m.features.map((f) => `
                          <label class="rbac-feat">
                            <input type="checkbox" data-rbac-feat="${esc(m.key)}:${esc(f.key)}"
                              ${mp.features?.[f.key] ? "checked" : ""} ${mp.enabled ? "" : "disabled"} />
                            <span>${esc(f.label)}</span>
                          </label>`).join("")}
                      </div>
                    </div>`;
                  }).join("")}
                </div>
              </div>`;
            }).join("")}
          </div>`;
      }
    } else if (state.adminTab === "teams") {
      host.innerHTML = `${tabsHtml}
        <div class="card">
          <div class="card-head">
            <div>
              <h2>Teams</h2>
              <p class="hint">Members share the team's role.</p>
            </div>
            <button class="btn" data-admin-add-team="1">+ Add Team</button>
          </div>
          ${state.adminTeams.length ? `<div class="table-wrap"><table class="data">
            <thead><tr><th>Team</th><th>Code</th><th>Assigned Role</th><th>Members</th><th>Action</th></tr></thead>
            <tbody>${state.adminTeams.map((t) => `
              <tr>
                <td><strong>${esc(t.team_name)}</strong><div class="muted" style="font-size:11.5px">${esc(t.description || "—")}</div></td>
                <td class="mono">${esc(humanize(t.team_code))}</td>
                <td>${t.role_name ? badge(t.role_name, "brand") : `<span class="muted">None</span>`}</td>
                <td>${(t.members || []).length
                  ? t.members.map((m) => `<span class="badge" style="margin:2px">${esc(m.full_name)}</span>`).join(" ")
                  : `<span class="muted">No members</span>`}</td>
                <td><button class="btn btn-secondary btn-sm" data-admin-edit-team="${esc(t.access_team_id)}">Edit</button></td>
              </tr>`).join("")}</tbody>
          </table></div>` : `<p class="hint">No teams created yet.</p>`}
        </div>`;
    }
  } catch (e) {
    host.innerHTML = `<div class="card"><p class="hint">${esc(e.message)}</p></div>`;
  }
}

/* ---------------- new action & admin listeners ---------------- */

document.addEventListener("change", (e) => {
  if (e.target.id === "policy-filter-setup") {
    state.policyFilterSetup = e.target.value;
    state.selectedPolicyId = null;
    renderPolicies();
    return;
  }
  if (e.target.id === "policy-filter-category") {
    state.policyFilterCategory = e.target.value;
    state.selectedPolicyId = null;
    renderPolicies();
    return;
  }
  if (e.target.id === "policy-create-cat-code") {
    state.policyCreateCatCode = e.target.value;
    renderPolicies();
    return;
  }
  if (e.target.id === "policy-create-det-cat") {
    state.policyCreateDetCat = e.target.value;
    if (state.policyCopyDraft) state.policyCopyDraft = null;
    renderPolicies();
    return;
  }
  if (e.target.id === "policy-create-fee-method") {
    state.policyCreateFeeMethod = e.target.value;
    renderPolicies();
    return;
  }
  if (e.target.id === "policy-create-rewards-method") {
    state.policyCreateRewardsMethod = e.target.value;
    renderPolicies();
    return;
  }
  if (e.target.id === "policy-create-setup-type") {
    state.policyCreateSetup = e.target.value;
    if (state.policyCopyDraft) state.policyCopyDraft = { ...state.policyCopyDraft, source_id: null };
    renderPolicies();
    return;
  }
  if (e.target.id === "policy-create-program") {
    state.policyCreateProgram = e.target.value;
    renderPolicies();
    return;
  }
  if (e.target.id === "policy-create-applies") {
    state.policyCreateApplies = e.target.value;
    if (state.policyCopyDraft) {
      state.policyCopyDraft = {
        ...state.policyCopyDraft,
        rules: { ...(state.policyCopyDraft.rules || {}), applies_to_category: e.target.value, catalogue_code: "*" },
      };
    }
    renderPolicies();
    return;
  }
  if (e.target.id === "policy-copy-from") {
    const pid = e.target.value;
    if (!pid) {
      state.policyCopyDraft = null;
      state.policyCreateApplies = "SUPPORT";
      renderPolicies();
      return;
    }
    const src = (state.allPoliciesCatalog || state.policies || []).find((x) => x.policy_id === pid);
    if (src) {
      const isSup = (src.policy_setup_type === "SUPPORT" || src.policy_setup_type === "NON_DETERMINISTIC" || ["SUPPORT", "WAIVER", "FORECLOSURE", "CANCELLATION"].includes(src.policy_category));
      const catToCode = { WAIVER: "FEE_WAIVER", FORECLOSURE: "LOAN_FORECLOSURE", CANCELLATION: "LOAN_CANCELLATION" };
      const rawApplies = src.policy_category === "SUPPORT"
        ? String(src.rules?.applies_to_category || "SUPPORT").toUpperCase()
        : "SUPPORT";
      const normApplies = (rawApplies === "COMPLAINT" || rawApplies === "COMPLAINTS")
        ? "COMPLAINTS"
        : (rawApplies === "QUERY" || rawApplies === "QUERIES")
          ? "QUERIES"
          : "SUPPORT";
      state.policyCreateSetup = isSup ? "NON_DETERMINISTIC" : "DETERMINISTIC";
      state.policyCreateProgram = src.program_id || state.policyCreateProgram || state.policyProgram;
      state.policyCreateApplies = normApplies;
      if (!isSup && ["FEE", "LOAN", "BILL", "BILLING_CYCLE"].includes(src.policy_category)) {
        state.policyCreateDetCat = src.policy_category;
      }
      const copiedRules = { ...(src.rules || {}) };
      if (!copiedRules.catalogue_code && catToCode[src.policy_category]) {
        copiedRules.catalogue_code = catToCode[src.policy_category];
      }
      state.policyCopyDraft = {
        source_id: src.policy_id,
        policy_code: `${src.policy_code}_COPY`,
        policy_category: src.policy_category,
        policy_name: `Copy of ${src.policy_name || humanize(src.policy_code)}`,
        rules: copiedRules,
      };
      renderPolicies();
    }
    return;
  }
});

document.addEventListener("focusin", (e) => {
  if (e.target.id === "policy-program-search") {
    e.target.dispatchEvent(new Event("input", { bubbles: true }));
  }
});

document.addEventListener("input", (e) => {
  if (e.target.id === "policy-program-search") {
    const raw = e.target.value.trim().toLowerCase();
    const q = raw === "all programs" ? "" : raw.replace(/^#/, "");
    const box = $("#policy-program-results");
    if (!box) return;
    const matches = (state.programs || []).filter((p) => {
      const hay = `${p.program_name} ${p.programme_code || ""} ${p.number || ""} ${p.program_id}`.toLowerCase();
      return !q || q.split(/\s+/).every((t) => hay.includes(t));
    });
    const allOpt = `<button type="button" class="dropdown-item" data-policy-program="">
      <strong>All Programs</strong> <span class="muted">· Show policies across every program</span>
    </button>`;
    box.innerHTML = allOpt + (matches.length
      ? matches.map((p) => `<button type="button" class="dropdown-item" data-policy-program="${esc(p.program_id)}">
          <strong>${esc(p.program_name)}</strong> <span class="muted mono">· #${esc(String(p.number || "—"))} · ${esc(p.programme_code || "")}</span>
        </button>`).join("")
      : `<div class="hint" style="padding:8px 10px">No matching programs</div>`);
    box.hidden = false;
    return;
  }
  if (e.target.id === "a360-customer-search") {
    state.lastSearchQuery = e.target.value;
    renderLandingRows();
    return;
  }
  if (e.target.id === "ops-sr-search") {
    state.opsSearch = e.target.value;
    renderOpsPendingRows();
    return;
  }
  if (e.target.id === "sr-search") {
    state.srSearch = e.target.value;
    renderRequestRows();
    return;
  }
  if (e.target.id === "waiver-tx-search") {
    const q = e.target.value.trim().toLowerCase();
    const sel = $("#waiver-fee-select");
    if (!sel) return;
    const matches = (state.modalWaiverFees || []).filter((f) => {
      const hay = `${f.number || ""} ${f.fee_charge_id} ${f.voucher_id || ""} ${f.fee_type_name || ""} ${f.fee_type}`.toLowerCase();
      return !q || q.split(/\s+/).every((t) => hay.includes(t));
    });
    sel.innerHTML = matches.map((f) => {
      const rem = Math.max(0, (f.fee_amount_paise || 0) - (f.waived_amount_paise || 0));
      return `<option value="${esc(f.fee_charge_id)}" data-rem="${rem}">#${esc(String(f.number || f.fee_charge_id.slice(0, 10)))} · ${esc(f.fee_type_name || humanize(f.fee_type))} · Fee ${money(f.fee_amount_paise)} (Remaining ${money(rem)})</option>`;
    }).join("") || `<option value="">No matching fee or charge</option>`;
    return;
  }
  if (e.target.id === "emi-waiver-search") {
    const q = e.target.value.trim().toLowerCase();
    const sel = $("#emi-waiver-select");
    if (!sel) return;
    const matches = (state.modalEmiInterests || []).filter((x) => {
      const hay = `${x.number || ""} ${x.entry_id} ${x.narrative || ""}`.toLowerCase();
      return !q || q.split(/\s+/).every((t) => hay.includes(t));
    });
    sel.innerHTML = matches.map((x) =>
      `<option value="${esc(x.entry_id)}" data-rem="${x.transaction_amount_paise}">#${esc(String(x.number || x.entry_id.slice(0, 10)))} · ${money(x.transaction_amount_paise)} · ${esc(x.narrative || "EMI Interest")} · ${shortDate(x.value_date)}</option>`
    ).join("") || `<option value="">No matching EMI interest entry</option>`;
    return;
  }
  if (e.target.id === "cb-tx-search") {
    const q = e.target.value.trim().toLowerCase();
    const sel = $("#cb-entry-select");
    if (!sel) return;
    const matches = (state.modalChargebackDebits || []).filter((x) => {
      const hay = `${x.number || ""} ${x.entry_id} ${x.narrative || ""} ${x.transaction_amount_paise / 100}`.toLowerCase();
      return !q || q.split(/\s+/).every((t) => hay.includes(t));
    });
    sel.innerHTML = matches.map((x) =>
      `<option value="${esc(x.entry_id)}" data-max="${x.transaction_amount_paise}">#${esc(String(x.number || x.entry_id.slice(0, 10)))} · ${money(x.transaction_amount_paise)} · ${esc(x.narrative || "Purchase")} · ${shortDate(x.value_date)}</option>`
    ).join("") || `<option value="">No matching authorised debit</option>`;
  }
});

document.addEventListener("change", (e) => {
  if (e.target.id === "surplus-ben-mode") {
    const isNew = e.target.value === "NEW";
    const ex = $("#surplus-existing-wrap");
    const nw = $("#surplus-new-wrap");
    if (ex) ex.hidden = isNew;
    if (nw) nw.hidden = !isNew;
    return;
  }
  if (e.target.id === "tx-type-filter") { state.txTypeFilter = e.target.value; renderAccountPanel(); return; }
  if (e.target.id === "ops-filter-cat") { state.opsCatFilter = e.target.value; renderOpsPendingRows(); return; }
  if (e.target.id === "ops-filter-type") { state.opsTypeFilter = e.target.value; renderOpsPendingRows(); return; }
  if (e.target.id === "ops-filter-actor") { state.opsActorFilter = e.target.value; renderOpsPendingRows(); return; }
  if (e.target.id === "sr-filter-cat") { state.srCategoryFilter = e.target.value; renderRequestRows(); return; }
  if (e.target.id === "sr-filter-type") { state.srTypeFilter = e.target.value; renderRequestRows(); return; }
  if (e.target.id === "sr-filter-status") { state.requestFilter = e.target.value; renderRequestRows(); return; }
  if (e.target.id === "sr-filter-wf") { state.srWorkflowFilter = e.target.value; renderRequestRows(); return; }
  if (e.target.id === "sr-filter-res") { state.srResolutionFilter = e.target.value; renderRequestRows(); return; }
  const dashToggle = e.target.closest("[data-rbac-dash]");
  if (dashToggle) {
    const dk = dashToggle.dataset.rbacDash;
    const on = dashToggle.checked;
    const label = dashToggle.nextElementSibling;
    if (label) label.textContent = on ? "Dashboard On" : "Dashboard Off";
    document.querySelectorAll(`[data-mod-card][data-mod-dash="${dk}"]`).forEach((card) => {
      card.classList.toggle("is-off", !on);
      const modCb = card.querySelector("[data-rbac-mod]");
      if (modCb) {
        modCb.checked = on;
        if (modCb.nextElementSibling) modCb.nextElementSibling.textContent = on ? "On" : "Off";
      }
      card.querySelectorAll("[data-rbac-feat]").forEach((cb) => {
        cb.disabled = !on;
        cb.checked = on;
      });
    });
    return;
  }
  const modToggle = e.target.closest("[data-rbac-mod]");
  if (modToggle) {
    const mk = modToggle.dataset.rbacMod;
    const on = modToggle.checked;
    const card = document.querySelector(`[data-mod-card="${mk}"]`);
    if (card) {
      card.classList.toggle("is-off", !on);
      const label = modToggle.nextElementSibling;
      if (label) label.textContent = on ? "On" : "Off";
      card.querySelectorAll("[data-rbac-feat]").forEach((cb) => {
        cb.disabled = !on;
        if (!on) cb.checked = false;
      });
    }
    const dk = modToggle.dataset.modDash;
    if (dk) {
      const dashCb = document.querySelector(`[data-rbac-dash="${dk}"]`);
      const anyOn = Array.from(document.querySelectorAll(`[data-rbac-mod][data-mod-dash="${dk}"]`)).some((c) => c.checked);
      if (dashCb) {
        dashCb.checked = anyOn;
        if (dashCb.nextElementSibling) dashCb.nextElementSibling.textContent = anyOn ? "Dashboard On" : "Dashboard Off";
      }
    }
    return;
  }
  const assignMode = e.target.closest("#user-assign-mode");
  if (assignMode) {
    const isTeam = assignMode.value === "TEAM";
    const roleWrap = $("#user-role-wrap");
    const teamWrap = $("#user-team-wrap");
    if (roleWrap) roleWrap.hidden = isTeam;
    if (teamWrap) teamWrap.hidden = !isTeam;
  }
});

document.addEventListener("click", async (e) => {
  // Dropdown toggle & outside click dismissal
  const ddToggle = e.target.closest("[data-dropdown-toggle]");
  if (ddToggle) {
    const menu = document.getElementById(ddToggle.dataset.dropdownToggle);
    if (menu) menu.hidden = !menu.hidden;
    return;
  }
  if (!e.target.closest(".dropdown")) {
    document.querySelectorAll(".dropdown-menu").forEach((m) => { m.hidden = true; });
  }

  const opsModalBtn = e.target.closest("[data-ops-modal]");
  if (opsModalBtn) {
    document.querySelectorAll(".dropdown-menu").forEach((m) => { m.hidden = true; });
    openOpsActionModal(opsModalBtn.dataset.opsModal);
    return;
  }

  const a360ModalBtn = e.target.closest("[data-a360-modal]");
  if (a360ModalBtn) {
    document.querySelectorAll(".dropdown-menu").forEach((m) => { m.hidden = true; });
    openA360ActionModal(a360ModalBtn.dataset.a360Modal);
    return;
  }

  if (e.target.closest("[data-a360-back-search]")) {
    state.profile = null;
    state.customer = null;
    state.accountId = null;
    state.context = null;
    $("#account-chip").textContent = "No account selected";
    $("#account-chip").classList.add("is-empty");
    renderLanding();
    return;
  }
  if (e.target.closest("[data-a360-clear-search]")) {
    renderLanding("");
    return;
  }
  if (e.target.closest("[data-a360-back]")) {
    state.accountId = null;
    state.context = null;
    if (state.profile) renderAccountPicker();
    else renderLanding();
    return;
  }
  const pickAcct = e.target.closest("[data-pick-account]");
  if (pickAcct) {
    await selectAccount(pickAcct.dataset.pickAccount);
    return;
  }
  const repay = e.target.closest("[data-repayment-toggle]");
  if (repay) {
    state.openRepayments = state.openRepayments || {};
    const id = repay.dataset.repaymentToggle;
    state.openRepayments[id] = !state.openRepayments[id];
    renderAccountPanel();
    return;
  }
  const simSub = e.target.closest("[data-sim-subtab]");
  if (simSub) {
    state.simSubTab = simSub.dataset.simSubtab;
    renderAccountPanel();
    return;
  }
  const simActFilter = e.target.closest("[data-sim-act-filter]");
  if (simActFilter) {
    state.simActFilter = simActFilter.dataset.simActFilter;
    renderAccountPanel();
    return;
  }
  const simDayToggle = e.target.closest("[data-sim-day-toggle]");
  if (simDayToggle) {
    state.openSimDays = state.openSimDays || {};
    const id = simDayToggle.dataset.simDayToggle;
    state.openSimDays[id] = !state.openSimDays[id];
    renderAccountPanel();
    return;
  }
  const a360Call = e.target.closest("[data-a360-inbound-call]");
  if (a360Call) {
    const slot = document.getElementById("a360-inline-voice");
    if (!slot) return;
    if (!slot.hidden) {
      slot.hidden = true;
      slot.innerHTML = "";
      return;
    }
    const c = state.context;
    const mobile = a360Call.dataset.a360InboundCall || c?.customer?.mobile_number || "";
    const accList = c ? [{
      account_id: c.account.account_id,
      customer_name: c.customer.full_name,
      mobile,
      program_name: c.program?.program_name || c.account.program_id,
    }] : [];
    if (typeof window.renderLiveVoiceStudioHtml === "function") {
      const fpBody = document.getElementById("footprint-body");
      if (fpBody && fpBody.querySelector("#vs-phone")) fpBody.innerHTML = "";
      slot.innerHTML = window.renderLiveVoiceStudioHtml(accList);
      slot.hidden = false;
      const phoneInp = slot.querySelector("#vs-phone");
      if (phoneInp && mobile) phoneInp.value = mobile;
      const modeSel = slot.querySelector("#vs-mode");
      if (modeSel) modeSel.value = "INBOUND";
      slot.scrollIntoView({ behavior: "smooth", block: "nearest" });
    } else {
      toast("Voice studio not loaded.", "error");
    }
    return;
  }
  const block = e.target.closest("[data-a360-block]");
  if (block) {
    const [level, mode] = block.dataset.a360Block.split("|");
    openBlockModal(level, mode);
    return;
  }
  const txSub = e.target.closest("[data-tx-subtab]");
  if (txSub) {
    state.txSubTab = txSub.dataset.txSubtab;
    renderAccountPanel();
    return;
  }

  // Admin tabs & modals
  const adminTab = e.target.closest("[data-admin-tab]");
  if (adminTab) {
    state.adminTab = adminTab.dataset.adminTab;
    state.adminEditingRoleId = null;
    renderAdmin();
    return;
  }
  if (e.target.closest("[data-admin-add-user]")) {
    openUserModal(null);
    return;
  }
  const editUserBtn = e.target.closest("[data-admin-edit-user]");
  if (editUserBtn) {
    const u = (state.adminUsers || []).find((x) => x.access_user_id === editUserBtn.dataset.adminEditUser);
    if (u) openUserModal(u);
    return;
  }
  const roleOpenBtn = e.target.closest("[data-admin-role-open]");
  if (roleOpenBtn) {
    state.adminEditingRoleId = roleOpenBtn.dataset.adminRoleOpen;
    renderAdmin();
    return;
  }
  if (e.target.closest("[data-admin-role-back]")) {
    state.adminEditingRoleId = null;
    renderAdmin();
    return;
  }
  if (e.target.closest("[data-admin-add-role]")) {
    openRoleCreateModal();
    return;
  }
  const saveRoleBtn = e.target.closest("#admin-save-role-btn");
  if (saveRoleBtn) {
    const roleId = saveRoleBtn.dataset.roleId;
    const perms = {};
    (state.adminModules || []).forEach((m) => {
      const modCb = document.querySelector(`[data-rbac-mod="${m.key}"]`);
      const feats = {};
      m.features.forEach((f) => {
        const fCb = document.querySelector(`[data-rbac-feat="${m.key}:${f.key}"]`);
        feats[f.key] = Boolean(modCb?.checked && fCb?.checked);
      });
      perms[m.key] = { enabled: Boolean(modCb?.checked), features: feats };
    });
    try {
      await api(`${CMS}/admin/roles/${encodeURIComponent(roleId)}`, {
        method: "PUT",
        body: {
          role_name: $("#role-edit-name")?.value,
          description: $("#role-edit-desc")?.value,
          permissions: perms,
        },
      });
      toast("Role & permissions saved.", "ok");
      await loadActorAccess();
      renderAdmin();
    } catch (err) { toast(`${err.code || "ERROR"}: ${err.message}`, "error"); }
    return;
  }
  if (e.target.closest("[data-admin-add-team]")) {
    openTeamModal(null);
    return;
  }
  const editTeamBtn = e.target.closest("[data-admin-edit-team]");
  if (editTeamBtn) {
    const t = (state.adminTeams || []).find((x) => x.access_team_id === editTeamBtn.dataset.adminEditTeam);
    if (t) openTeamModal(t);
    return;
  }

  // Operations queue actions
  const approveBtn = e.target.closest("[data-ops-approve]");
  if (approveBtn) {
    const srId = approveBtn.dataset.opsApprove;
    const preview = await api(`${CRM}/service-requests/${srId}/preview`).catch(() => null);
    const { confirmed, remarks } = await confirmDialog({
      title: "Approve & Execute NSTP Request",
      message: preview?.summary || "Approving this request will immediately execute the underlying financial or account action.",
      detailHtml: typeof effectPreviewHtml === "function" ? effectPreviewHtml(preview) : "",
      confirmLabel: preview?.irreversible ? "Approve — cannot be undone" : "Approve & Execute",
      danger: Boolean(preview?.irreversible),
      requireRemarks: true,
      defaultRemarks: "Approved via Operations",
    });
    if (!confirmed) return;
    try {
      const out = await api(`${CRM}/service-requests/${srId}`, {
        method: "PATCH", body: { status: "RESOLVED", resolution: remarks },
      });
      toast("Approved & executed.", "ok");
      showModal("Approved & Executed", out);
      renderOperations();
    } catch (err) { toast(`${err.code}: ${err.message}`, "error"); }
    return;
  }

  const rejectBtn = e.target.closest("[data-ops-reject]");
  if (rejectBtn) {
    const srId = rejectBtn.dataset.opsReject;
    const { confirmed, remarks } = await confirmDialog({
      title: "Reject Service Request",
      message: "Are you sure you want to reject this pending NSTP service request?",
      confirmLabel: "Reject Request",
      danger: true,
      requireRemarks: true,
      defaultRemarks: "Rejected by Operations",
    });
    if (!confirmed) return;
    try {
      await api(`${CRM}/service-requests/${srId}`, {
        method: "PATCH", body: { status: "REJECTED", resolution: remarks },
      });
      toast("Request rejected.", "ok");
      renderOperations();
    } catch (err) { toast(`${err.code}: ${err.message}`, "error"); }
    return;
  }

  const advBtn = e.target.closest("[data-ops-dispute-advance]");
  if (advBtn) {
    const { confirmed } = await confirmDialog({
      title: "Advance Chargeback Stage",
      message: "Move this chargeback to the next dispute lifecycle stage?",
      confirmLabel: "Advance Stage",
    });
    if (!confirmed) return;
    try {
      const out = await api(`${CMS}/disputes/${advBtn.dataset.opsDisputeAdvance}/advance`, {
        method: "POST", body: {},
      });
      toast(`Moved to stage ${humanize(out.stage || "next")}.`, "ok");
      renderOperations();
    } catch (err) { toast(`${err.code}: ${err.message}`, "error"); }
    return;
  }

  const pcBtn = e.target.closest("[data-ops-dispute-pc]");
  if (pcBtn) {
    const { confirmed } = await confirmDialog({
      title: "Issue Provisional Credit",
      message: "Issue provisional credit to the customer's account for this open chargeback?",
      confirmLabel: "Issue Provisional Credit",
    });
    if (!confirmed) return;
    try {
      await api(`${CMS}/disputes/${pcBtn.dataset.opsDisputePc}/provisional-credit`, {
        method: "POST", body: {},
      });
      toast("Provisional credit issued.", "ok");
      renderOperations();
    } catch (err) { toast(`${err.code}: ${err.message}`, "error"); }
    return;
  }

  const resBtn = e.target.closest("[data-ops-dispute-resolve]");
  if (resBtn) {
    const merchantLiable = resBtn.dataset.liable === "merchant";
    const { confirmed, remarks } = await confirmDialog({
      title: merchantLiable ? "Resolve Chargeback — Merchant Liable" : "Resolve Chargeback — Customer Liable",
      message: merchantLiable
        ? "Confirm resolving this dispute in the customer's favour (Merchant Liable)."
        : "Confirm resolving this dispute against the customer (Customer Liable). Any provisional credit will be reversed.",
      confirmLabel: merchantLiable ? "Confirm Merchant Liable" : "Confirm Customer Liable",
      danger: !merchantLiable,
      requireRemarks: true,
      defaultRemarks: merchantLiable ? "Merchant liable" : "Customer liable",
    });
    if (!confirmed) return;
    try {
      const out = await api(`${CMS}/disputes/${resBtn.dataset.opsDisputeResolve}/resolve`, {
        method: "POST", body: { merchant_liable: merchantLiable, reason: remarks },
      });
      toast("Chargeback resolved.", "ok");
      showModal("Chargeback Resolution", out);
      renderOperations();
    } catch (err) { toast(`${err.code}: ${err.message}`, "error"); }
    return;
  }
});

document.addEventListener("submit", async (e) => {
  if (e.target.closest("#a360-search-form")) {
    e.preventDefault();
    const q = $("#a360-customer-search")?.value?.trim() || "";
    renderLanding(q);
    return;
  }
  const form = e.target.closest("form[data-form]");
  if (!form) return;
  const kind = form.dataset.form;
  if (!kind || (!kind.startsWith("a360-") && !kind.startsWith("ops-") && !kind.startsWith("admin-"))) return;
  e.preventDefault();
  e.stopImmediatePropagation();
  const fd = new FormData(form);
  const data = Object.fromEntries(fd.entries());
  try {
    if (kind === "a360-waiver") {
      const params = { fee_charge_id: data.fee_charge_id, reason: data.reason };
      if (data.amount) params.amount_paise = rupeesToPaise(data.amount);
      const out = await api(`${CMS}/accounts/${state.accountId}/service-requests`, {
        method: "POST", body: { catalogue_code: "FEE_WAIVER", description: data.reason, parameters: params },
      });
      closeModal();
      toast("Fee Waiver sent for approval.", "ok");
      showModal("Fee Waiver Logged", out);
    } else if (kind === "a360-emi-waiver") {
      const params = { entry_id: data.entry_id, reason: data.reason };
      if (data.amount) params.amount_paise = rupeesToPaise(data.amount);
      const out = await api(`${CMS}/accounts/${state.accountId}/service-requests`, {
        method: "POST", body: { catalogue_code: "INTEREST_WAIVER", description: data.reason, parameters: params },
      });
      closeModal();
      toast("EMI Interest Waiver sent for approval.", "ok");
      showModal("EMI Interest Waiver Logged", out);
    } else if (kind === "a360-card-block") {
      const isPerm = data.mode === "PERMANENT";
      const { confirmed } = await confirmDialog({
        title: isPerm ? "Confirm Permanent Card Block" : "Confirm Temporary Card Block",
        message: isPerm
          ? "Permanently blocking this card is irrevocable and takes effect immediately (STP). Proceed?"
          : "Temporarily block this card immediately (STP)?",
        confirmLabel: isPerm ? "Permanently Block Card" : "Temporarily Block Card",
        danger: isPerm,
      });
      if (!confirmed) return;
      const out = await api(`${CMS}/accounts/${state.accountId}/service-requests`, {
        method: "POST", body: {
          catalogue_code: "CARD_BLOCK",
          description: data.reason || `${data.mode} card block`,
          parameters: { card_id: data.card_id, mode: data.mode, reason: data.reason || "" },
        },
      });
      closeModal();
      toast("Card blocked.", "ok");
      showModal("Card Block Applied", out);
      await refresh();
    } else if (kind === "a360-limit") {
      const out = await api(`${CMS}/accounts/${state.accountId}/service-requests`, {
        method: "POST", body: {
          catalogue_code: "LIMIT_INCREASE", description: data.reason,
          parameters: { new_allocated_limit_paise: rupeesToPaise(data.new_limit), reason: data.reason },
        },
      });
      toast("Limit Increase sent for approval.", "ok");
      showModal("Limit Increase Logged", out);
    } else if (kind === "a360-close") {
      const { confirmed } = await confirmDialog({
        title: "Confirm Account Closure Request",
        message: "Submit an NSTP account closure request to Operations for this account?",
        confirmLabel: "Submit Closure Request",
        danger: true,
      });
      if (!confirmed) return;
      const out = await api(`${CMS}/accounts/${state.accountId}/service-requests`, {
        method: "POST", body: {
          catalogue_code: "ACCOUNT_CLOSURE", description: data.reason,
          parameters: { reason: data.reason },
        },
      });
      closeModal();
      toast("Account Closure sent for approval.", "ok");
      showModal("Account Closure Logged", out);
    } else if (kind === "a360-card-replace") {
      const out = await api(`${CMS}/accounts/${state.accountId}/service-requests`, {
        method: "POST", body: {
          catalogue_code: "CARD_REPLACEMENT", description: data.reason,
          parameters: { card_id: data.card_id, reason: data.reason },
        },
      });
      closeModal();
      toast("Card Replacement sent for approval.", "ok");
      showModal("Card Replacement Logged", out);
    } else if (kind === "a360-supp-card") {
      const out = await api(`${CMS}/accounts/${state.accountId}/service-requests`, {
        method: "POST", body: {
          catalogue_code: "SUPPLEMENTARY_CARD", description: data.reason || "Supplementary card for self",
          parameters: {
            network: data.network || "VISA",
            reason: data.reason || "Supplementary card for self",
          },
        },
      });
      closeModal();
      toast("Supplementary Card (Self) sent for approval.", "ok");
      showModal("Supplementary Card Logged", out);
    } else if (kind === "a360-addon-card") {
      const out = await api(`${CMS}/accounts/${state.accountId}/service-requests`, {
        method: "POST", body: {
          catalogue_code: "ADDON_CARD", description: data.reason,
          parameters: {
            holder_name: data.holder_name,
            relationship: data.relationship,
            network: data.network || "VISA",
            reason: data.reason,
          },
        },
      });
      closeModal();
      toast("Add-On Card (Relative) sent for approval.", "ok");
      showModal("Add-On Card Logged", out);
    } else if (kind === "a360-channel-controls") {
      const controls = {
        domestic_ecom: form.querySelector('[name="domestic_ecom"]').checked,
        domestic_pos: form.querySelector('[name="domestic_pos"]').checked,
        domestic_atm: form.querySelector('[name="domestic_atm"]').checked,
        international_ecom: form.querySelector('[name="international_ecom"]').checked,
      };
      const channel_limits = {};
      for (const ch of ["ONLINE", "POS", "ATM", "CONTACTLESS"]) {
        const raw = data[`limit_${ch}`];
        if (raw !== undefined && raw !== "") channel_limits[ch] = rupeesToPaise(raw);
      }
      const out = await api(`${CMS}/accounts/${state.accountId}/service-requests`, {
        method: "POST", body: {
          catalogue_code: "CHANNEL_LIMIT_TOGGLE",
          description: "Channel controls updated",
          parameters: { card_id: data.card_id, controls, channel_limits },
        },
      });
      closeModal();
      toast("Channel controls updated.", "ok");
      showModal("Channel Controls Applied", out);
      await refresh();
    } else if (kind === "a360-surplus-withdrawal") {
      const amountPaise = Number(data.amount_paise || 0);
      let benId = data.beneficiary_id;
      if (data.ben_mode === "NEW") {
        if (!data.account_holder_name || !data.bank_name || !data.account_number || !data.ifsc_code) {
          toast("Please fill all new beneficiary bank details (Holder, Bank, Account No, 11-char IFSC).", "error");
          return;
        }
      }
      const { confirmed } = await confirmDialog({
        title: "Confirm Surplus Withdrawal Request",
        message: data.ben_mode === "NEW"
          ? `Register ${data.bank_name} (IFSC ${data.ifsc_code.toUpperCase()}) and submit an NSTP surplus transfer of ${money(amountPaise)}?`
          : `Submit an NSTP surplus transfer of ${money(amountPaise)} to the selected beneficiary bank account?`,
        confirmLabel: "Submit Withdrawal Request",
      });
      if (!confirmed) return;
      if (data.ben_mode === "NEW") {
        const added = await api(`${CMS}/customers/${encodeURIComponent(state.context.customer.customer_id)}/beneficiaries`, {
          method: "POST",
          body: {
            account_holder_name: data.account_holder_name,
            bank_name: data.bank_name,
            account_number: data.account_number,
            ifsc_code: data.ifsc_code.trim().toUpperCase(),
            account_type: data.account_type || "SAVINGS",
          },
        });
        benId = added.beneficiary?.beneficiary_id;
      }
      const out = await api(`${CMS}/accounts/${state.accountId}/service-requests`, {
        method: "POST",
        body: {
          catalogue_code: "SURPLUS_WITHDRAWAL",
          description: data.reason,
          parameters: {
            beneficiary_id: benId,
            amount_paise: amountPaise,
            reason: data.reason,
          },
        },
      });
      closeModal();
      toast("Surplus Withdrawal sent for approval.", "ok");
      showModal("Surplus Withdrawal Logged", out);
    } else if (kind === "a360-chargeback") {
      const out = await api(`${CMS}/accounts/${state.accountId}/service-requests`, {
        method: "POST", body: {
          catalogue_code: "CHARGEBACK", description: data.reason,
          parameters: {
            entry_id: data.entry_id || null,
            amount_paise: rupeesToPaise(data.amount),
            reason: data.reason,
          },
        },
      });
      toast("Chargeback sent for approval.", "ok");
      showModal("Chargeback Logged", out);
    } else if (kind === "ops-direct-settlement") {
      const { confirmed } = await confirmDialog({
        title: "Confirm Direct Settlement",
        message: `Post a direct settlement of INR ${data.amount} (${data.channel} · ${data.merchant}) onto this account ledger?`,
        confirmLabel: "Post Settlement",
      });
      if (!confirmed) return;
      const out = await api(`${CMS}/admin/operations/direct-settlement`, {
        method: "POST", body: {
          account_id: data.account_id,
          amount_paise: rupeesToPaise(data.amount),
          channel: data.channel, merchant_name: data.merchant,
        },
      });
      closeModal();
      toast("Direct settlement posted.", "ok");
      showModal("Direct Settlement Posted", out);
      renderOperations();
    } else if (kind === "ops-post-fee") {
      const { confirmed } = await confirmDialog({
        title: "Confirm Fee / Charge Posting",
        message: `Post ${humanize(data.fee_code)} (with applicable GST) to this account?`,
        confirmLabel: "Post Fee / Charge",
      });
      if (!confirmed) return;
      const out = await api(`${CMS}/accounts/${data.account_id}/fees`, {
        method: "POST", body: {
          fee_code: data.fee_code,
          base_amount_paise: rupeesToPaise(data.base_amount || 0),
        },
      });
      closeModal();
      toast("Fee / Charge posted.", "ok");
      showModal("Fee Posted", out);
      renderOperations();
    } else if (kind === "ops-repayment") {
      const { confirmed } = await confirmDialog({
        title: "Confirm Repayment Receipt",
        message: `Record and apportion a repayment of INR ${data.amount} via ${data.channel} on this account?`,
        confirmLabel: "Record Repayment",
      });
      if (!confirmed) return;
      const out = await api(`${CMS}/accounts/${data.account_id}/repayments`, {
        method: "POST", body: {
          amount_paise: rupeesToPaise(data.amount),
          channel: data.channel,
        },
      });
      closeModal();
      toast("Repayment recorded & apportioned.", "ok");
      showModal("Repayment Recorded", out);
      renderOperations();
    } else if (kind === "ops-bank-close") {
      const isWO = data.mode === "writeoff";
      const { confirmed } = await confirmDialog({
        title: isWO ? "Confirm Account Write-Off" : "Confirm Bank Account Closure",
        message: isWO
          ? "Writing off this account is permanent and irreversible. Are you sure you want to proceed?"
          : "Closing this account directly from Back Office is permanent. Are you sure you want to proceed?",
        confirmLabel: isWO ? "Execute Write-Off" : "Close Account",
        danger: true,
      });
      if (!confirmed) return;
      const endpoint = isWO
        ? `${CMS}/accounts/${data.account_id}/write-off`
        : `${CMS}/accounts/${data.account_id}/close`;
      const out = await api(endpoint, {
        method: "POST", body: { reason: data.reason },
      });
      closeModal();
      toast(isWO ? "Account written off." : "Account closed.", "ok");
      showModal("Account Action Complete", out);
      renderOperations();
    } else if (kind === "admin-user-save") {
      const isTeam = data.assignment_mode === "TEAM";
      const payload = {
        full_name: data.full_name,
        email: data.email || null,
        team_id: isTeam ? (data.team_id || null) : null,
        direct_role_id: isTeam ? null : (data.direct_role_id || null),
      };
      if (data.access_user_id) {
        payload.status = data.status || "ACTIVE";
        await api(`${CMS}/admin/users/${encodeURIComponent(data.access_user_id)}`, {
          method: "PUT", body: payload,
        });
        toast("User updated.", "ok");
      } else {
        payload.user_code = data.user_code;
        await api(`${CMS}/admin/users`, { method: "POST", body: payload });
        toast("User created.", "ok");
      }
      closeModal();
      await loadActorAccess();
      renderAdmin();
    } else if (kind === "admin-role-create") {
      const out = await api(`${CMS}/admin/roles`, {
        method: "POST",
        body: {
          role_code: data.role_code,
          role_name: data.role_name,
          description: data.description || null,
          permissions: {},
        },
      });
      state.adminEditingRoleId = out.role?.role_id || state.adminEditingRoleId;
      closeModal();
      toast("Role created. Configure its dashboard & module permissions below.", "ok");
      renderAdmin();
    } else if (kind === "admin-team-save") {
      const memberIds = fd.getAll("member_user_ids");
      if (data.access_team_id) {
        await api(`${CMS}/admin/teams/${encodeURIComponent(data.access_team_id)}`, {
          method: "PUT",
          body: {
            team_name: data.team_name,
            description: data.description || null,
            role_id: data.role_id,
            member_user_ids: memberIds,
          },
        });
        toast("Team updated.", "ok");
      } else {
        await api(`${CMS}/admin/teams`, {
          method: "POST",
          body: {
            team_code: data.team_code,
            team_name: data.team_name,
            description: data.description || null,
            role_id: data.role_id,
            member_user_ids: memberIds,
          },
        });
        toast("Team created.", "ok");
      }
      closeModal();
      await loadActorAccess();
      renderAdmin();
    }
  } catch (err) {
    toast(`${err.code || "ERROR"}: ${err.message}`, "error");
  }
}, true);

/* voice harness: start a fresh call */
document.addEventListener("click", (e) => {
  const btn = e.target.closest("[data-harness-new-call]");
  if (!btn) return;
  const form = btn.closest("form");
  const account = form?.elements?.account_id?.value;
  if (account && state.harnessSessions) delete state.harnessSessions[account];
  const out = document.getElementById("adk-chat-output");
  if (out) out.innerHTML = "";
  toast("Started a new call. The next message begins a fresh session.", "ok");
});
