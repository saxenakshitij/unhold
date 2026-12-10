/* Unhold consumer app: sign in by mobile, read and manage the account, call support. */
const API = "/api/app/v1";
const state = { token: null, customer: null, accounts: [], account: null,
                call: null, callBusy: false, route: "login" };

const $ = (sel) => document.querySelector(sel);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => (
  { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const money = (paise, currency = "INR") => {
  const sign = paise < 0 ? "-" : "";
  const value = Math.abs(paise || 0) / 100;
  return `${sign}${currency === "INR" ? "₹" : currency + " "}` +
    value.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
};
const shortDate = (iso) => iso ? new Date(iso).toLocaleDateString("en-IN",
  { day: "2-digit", month: "short", year: "numeric" }) : "—";
const shortTime = (iso) => iso ? new Date(iso).toLocaleTimeString("en-IN",
  { hour: "2-digit", minute: "2-digit" }) : "";
const ACRONYMS = new Set(["EMI", "GST", "UPI", "ATM", "OTP", "MCC", "CGST", "SGST", "IGST", "EOD"]);
const human = (v) => String(v ?? "").toLowerCase().replace(/_/g, " ")
  .replace(/\b\w+/g, (w) => (ACRONYMS.has(w.toUpperCase()) ? w.toUpperCase() : w[0].toUpperCase() + w.slice(1)));

/* Status words a customer understands, in the DLS pill tones
   (ok emerald · warn amber · bad crimson · brand cobalt · muted slate). */
const STATUS = {
  TOTAL_PAID: ["Paid", "ok"], PAID: ["Paid", "ok"], OVERDUE_TOTAL_PAID: ["Paid late", "ok"],
  MINIMUM_PAID: ["Minimum paid", "warn"], PARTIALLY_PAID: ["Partly paid", "warn"],
  OVERDUE_MINIMUM_PAID: ["Minimum paid late", "warn"],
  OVERDUE: ["Overdue", "bad"], UNPAID: ["Due", "brand"], GENERATED: ["Due", "brand"],
  CARRY_FORWARD: ["Carried forward", "muted"],
  OPEN: ["Active", "ok"], ACTIVE: ["Active", "ok"], CLOSED: ["Closed", "muted"],
  CANCELLED: ["Cancelled", "muted"], FORECLOSED: ["Closed early", "muted"],
  SCHEDULED: ["Upcoming", "muted"], POSTED: ["Billed", "brand"],
};
const statusWord = (s) => (STATUS[s] || [human(s)])[0];
const pill = (s) => {
  const [label, tone] = STATUS[s] || [human(s), "muted"];
  return `<span class="pill ${tone}">${esc(label)}</span>`;
};
const isPaid = (s) => ["TOTAL_PAID", "PAID", "OVERDUE_TOTAL_PAID"].includes(s);

/* Service errors are worded for bank staff; these say the same thing to a customer. */
const FRIENDLY = {
  ALREADY_CONVERTED: "This purchase is already on EMI.",
  NOT_CONVERTIBLE: "Only purchases can be converted to EMI.",
  LOAN_AMOUNT_NOT_ALLOWED: "This amount can't be converted to EMI.",
  TENURE_NOT_OFFERED: "That tenure isn't offered. Pick another.",
  LOAN_TENURE_NOT_ALLOWED: "That tenure isn't offered. Pick another.",
  QUOTE_EXPIRED: "That offer has expired. Pick the tenure again for a fresh one.",
  QUOTE_ALREADY_CONSUMED: "That offer was already used. Check your loans.",
  DISPUTE_EXCEEDS_TRANSACTION: "That's more than is left to dispute on this transaction.",
  ACCOUNT_NOT_ACTIVE: "This account isn't active, so this can't be done in the app.",
  CARD_REPLACEMENT_BLOCKED: "A new card can't be issued on this account right now. Call support.",
  INSUFFICIENT_POINTS: "You don't have that many points.",
  REWARDS_NOT_OFFERED: "This card doesn't earn reward points.",
};

async function api(path, { method = "GET", body, idem } = {}) {
  let res;
  try {
    res = await fetch(API + path, {
      method,
      headers: { "Content-Type": "application/json",
                 ...(state.token ? { "X-Consumer-Token": state.token } : {}),
                 // The same key on a retry makes the bank replay, not repeat, a payment.
                 ...(idem ? { "Idempotency-Key": idem } : {}) },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    const err = new Error("You're offline or the bank can't be reached. Check your connection and try again.");
    err.code = "NETWORK"; throw err;
  }
  if (res.ok && (res.headers.get("content-type") || "").includes("application/pdf")) return res.blob();
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const code = data?.error?.code;
    let message = FRIENDLY[code] || data?.error?.message;
    if (!message && res.status === 422) message = "Check what you entered and try again.";
    if (!message) message = res.status >= 500 ? "Something went wrong on our side. Try again in a moment." : "That didn't work. Try again.";
    const err = new Error(message); err.code = code; err.details = data?.error?.details; throw err;
  }
  return data;
}

const newKey = () => (crypto.randomUUID ? crypto.randomUUID() : `${Date.now()}-${Math.random()}`);

/* Run an action once per tap: the button is disabled while it runs, and a retry
   after a failure reuses the key so the bank never does it twice. */
async function once(button, fn) {
  if (!button || button.disabled) return;
  const label = button.textContent;
  button.dataset.key = button.dataset.key || newKey();
  button.disabled = true; button.setAttribute("aria-busy", "true"); button.textContent = "Please wait…";
  try {
    const out = await fn(button.dataset.key);
    delete button.dataset.key;
    return out;
  } catch (err) {
    if (err.code === "CONSUMER_UNAUTHORISED") { signOut("Your session ended. Sign in again."); return; }
    toast(err.message, "error");
    // A refusal (4xx) means the bank did nothing: the next try is a new request.
    if (err.code && err.code !== "NETWORK") delete button.dataset.key;
  } finally {
    if (button.isConnected) { button.disabled = false; button.removeAttribute("aria-busy"); button.textContent = label; }
  }
}

async function refreshAccounts() {
  const me = await api("/me");
  state.accounts = me.accounts || [];
  state.account = state.accounts.find((a) => a.account_id === state.account?.account_id) || state.accounts[0];
}

function toast(message, tone = "info") {
  document.querySelectorAll(".toast").forEach((t) => t.remove());  // one at a time, newest wins
  const el = document.createElement("div");
  el.className = `toast ${tone === "error" ? "error" : ""}`;
  el.setAttribute("role", tone === "error" ? "alert" : "status");
  el.textContent = message;
  document.body.appendChild(el);
  setTimeout(() => el.remove(), 4000);
}

/* ---------------- shell ---------------- */
function setChrome(show) {
  $("#appbar").hidden = !show;
  $("#tabbar").hidden = !show;
  if (show && state.customer) {
    $("#who").textContent = state.customer.name;
    $("#sub").textContent = state.account
      ? `${state.account.program_name || human(state.account.product_type)} · #${state.account.number}`
      : state.customer.cif;
    const pick = $("#account-pick");
    pick.hidden = state.accounts.length < 2;
    pick.innerHTML = state.accounts.map((a) => `<option value="${esc(a.account_id)}"
      ${a.account_id === state.account?.account_id ? "selected" : ""}>${esc(a.program_name || a.number)} · #${esc(String(a.number))}</option>`).join("");
    $("#avatar").textContent = (state.customer.name || "?").trim().charAt(0).toUpperCase();
  }
  document.querySelectorAll(".tabbar a").forEach((a) => {
    const on = a.dataset.tab === state.route;
    a.classList.toggle("is-active", on);
    if (on) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
  });
}

/* ---------------- screens ---------------- */
function renderLogin() {
  state.token = null; state.customer = null; state.accounts = []; state.account = null;
  if (typeof liveCall !== "undefined" && liveCall.active) liveCall.end(true);
  if (typeof incoming !== "undefined") incoming.stop();
  setChrome(false);
  $("#screen").innerHTML = `
    <div class="login-wrap">
      <div class="login-hero">
        <div class="login-mark">U</div>
        <h1 class="title">Welcome to Unhold</h1>
        <p class="muted" style="margin:8px 0 0">Sign in with your registered mobile number to manage your card, bills, EMIs, and support.</p>
      </div>
      <form id="login-form" class="card" style="display:flex;flex-direction:column;gap:14px" novalidate>
        <div class="field">
          <label for="mobile">Registered mobile number</label>
          <div class="phone-input-group">
            <span class="phone-prefix">+91</span>
            <input id="mobile" name="mobile" inputmode="numeric" autocomplete="tel"
              placeholder="10-digit mobile number" maxlength="13" required />
          </div>
        </div>
        <button class="btn block" type="submit">Continue securely</button>
      </form>
      <div class="login-trust">
        <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="11" width="18" height="11" rx="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/></svg>
        <span>Bank-grade encrypted session · Sunrise Bank</span>
      </div>
    </div>`;
  $("#login-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const mobile = $("#mobile").value.replace(/[^0-9+]/g, "");
    if (!/^\+?[0-9]{10,15}$/.test(mobile)) { toast("Enter your 10-digit mobile number.", "error"); $("#mobile").focus(); return; }
    await once(e.submitter || $("#login-form button"), async () => {
      const data = await api("/login", { method: "POST", body: { mobile } });
      state.token = data.token; state.customer = data.customer;
      state.accounts = data.accounts || [];
      state.account = state.accounts[0] || null;
      sessionStorage.removeItem("unhold.consumer.call");
      sessionStorage.setItem("unhold.consumer.token", state.token);
      location.hash = "#/home";
    });
  });
}

function daysBetween(iso) {
  if (!iso) return null;
  const target = new Date(iso);
  const now = new Date();
  target.setHours(0, 0, 0, 0);
  now.setHours(0, 0, 0, 0);
  return Math.round((target - now) / 86400000);
}

async function renderHome() {
  state.route = "home";
  setChrome(true);
  const a = state.account;
  const txns = await api(`/accounts/${a.account_id}/transactions?limit=5`);
  const loanOnly = a.product_type === "PERSONAL_LOAN";
  const usedPct = a.total_paise ? Math.min(100, Math.round(a.used_paise * 100 / a.total_paise)) : 0;
  const barTone = usedPct >= 85 ? "bad" : usedPct >= 65 ? "warn" : "";
  const due = a.next_due;
  const paid = due && isPaid(due.status);
  const overdue = due && due.status.startsWith("OVERDUE") && !paid;
  const dueDays = due ? daysBetween(due.due_date) : null;
  const dueCountdown = !due || paid ? "" : overdue
    ? `<span class="pill bad">${Math.abs(dueDays || 0)}d overdue</span>`
    : dueDays === 0 ? `<span class="pill warn">Due today</span>`
    : dueDays > 0 && dueDays <= 7 ? `<span class="pill warn">Due in ${dueDays}d</span>`
    : `<span class="pill brand">Due ${shortDate(due.due_date)}</span>`;
  const paidPct = due && due.total_due_paise > 0
    ? Math.min(100, Math.round((due.paid_paise || 0) * 100 / due.total_due_paise)) : (paid ? 100 : 0);
  const activeLoans = Number(a.active_loans_count || 0);
  const monthlyEmi = Number(a.monthly_emi_paise || 0);

  $("#screen").innerHTML = `
    <section class="balance" aria-label="Balance">
      <div class="balance-top">
        <div class="label">${loanOnly ? "Loan outstanding" : "Total outstanding"}</div>
        <span class="balance-badge">${esc(a.program_name || human(a.product_type))}</span>
      </div>
      <div class="amount">${money(a.outstanding_paise, a.currency)}</div>
      <div class="sub">
        <span>Billed ${money(a.billed_paise)}</span>
        <span>·</span>
        <span>Unbilled ${money(a.unbilled_paise)}</span>
      </div>
      ${loanOnly ? "" : `<div class="split">
        <div><span>Credit limit</span><strong>${money(a.total_paise)}</strong></div>
        <div><span>Available</span><strong>${money(a.available_paise)}</strong></div>
        ${a.cash_available_paise ? `<div><span>Cash limit</span><strong>${money(a.cash_available_paise)}</strong></div>` : ""}
      </div>
      <div class="bar" role="meter" aria-valuenow="${usedPct}" aria-valuemin="0" aria-valuemax="100" aria-label="Limit used"><i class="${barTone}" style="width:${usedPct}%"></i></div>
      <div class="bar-legend"><span>${usedPct}% limit utilised</span><span>${money(a.available_paise)} available</span></div>`}
    </section>

    ${due ? `<section class="card ${overdue ? "is-overdue" : ""}">
      <div class="card-top">
        <div>
          <div class="eyebrow">${paid ? "Last statement" : overdue ? "Payment overdue" : "Current bill due"}</div>
          <div class="figure">${money(paid ? due.paid_paise : Math.max(0, due.total_due_paise - (due.paid_paise || 0)))}</div>
          <div class="muted">${paid ? `Paid in full · Statement #${esc(String(due.number))}` : `Statement #${esc(String(due.number))} · ${overdue ? "Was due" : "Due"} ${shortDate(due.due_date)}`}</div>
        </div>
        ${dueCountdown || pill(due.status)}
      </div>
      <div class="prog-track"><div class="prog-fill ${paid ? "ok" : overdue ? "bad" : ""}" style="width:${paidPct}%"></div></div>
      <div class="prog-meta">
        <span>Paid ${money(due.paid_paise || 0)} of ${money(due.total_due_paise)}</span>
        <span>${paid ? "Settled" : `Min due ${money(due.minimum_due_paise)}`}</span>
      </div>
      ${overdue ? `<p class="note bad">Pay at least the minimum due (${money(due.minimum_due_paise)}) to avoid additional late charges.</p>` : ""}
      <div class="btn-row">
        ${paid ? `<a class="btn secondary block" href="#/bills/${esc(due.bill_id)}" style="grid-column:span 2">View statement</a>`
          : `<a class="btn block" href="#/pay">Pay now</a><a class="btn secondary block" href="#/bills/${esc(due.bill_id)}">Statement</a>`}
      </div>
    </section>` : `<section class="card"><div class="eyebrow">Next payment</div>
      <p class="muted" style="margin:6px 0 0">No statement generated yet. Your spends will appear on the next billing date.</p></section>`}

    <nav class="quick" aria-label="Quick actions">
      <a href="#/pay">
        <span class="qi emerald" aria-hidden="true"><svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2.2"><path d="M6 3h12"/><path d="M6 8h12"/><path d="m6 13 8.5 8"/><path d="M6 13h3a4.5 4.5 0 0 0 0-9"/></svg></span>
        Pay
      </a>
      ${loanOnly ? "" : `<a href="#/card">
        <span class="qi" aria-hidden="true"><svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2"><rect x="2" y="5" width="20" height="14" rx="2"/><line x1="2" y1="10" x2="22" y2="10"/></svg></span>
        Card
      </a>`}
      <a href="#/loans">
        ${activeLoans > 0 ? `<span class="quick-badge">${activeLoans}</span>` : ""}
        <span class="qi violet" aria-hidden="true"><svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="4" width="18" height="18" rx="2"/><line x1="16" y1="2" x2="16" y2="6"/><line x1="8" y1="2" x2="8" y2="6"/><line x1="3" y1="10" x2="21" y2="10"/></svg></span>
        Loans
      </a>
      <a href="#/requests">
        <span class="qi amber" aria-hidden="true"><svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2"><path d="M9 11l3 3L22 4"/><path d="M21 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11"/></svg></span>
        Requests
      </a>
    </nav>

    <a class="gateway-card" href="#/loans">
      <div class="gateway-ico" aria-hidden="true">
        <svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 2v20M17 5H9.5a3.5 3.5 0 0 0 0 7h5a3.5 3.5 0 0 1 0 7H6"/></svg>
      </div>
      <div class="gateway-body">
        <div class="gateway-title">Loans &amp; EMI Hub</div>
        <div class="gateway-sub">${activeLoans > 0
          ? `${activeLoans} active ${activeLoans === 1 ? "loan" : "loans"} · ${money(monthlyEmi)}/mo EMI`
          : (a.emi_offered ? "Split big spends into flexible monthly EMIs" : "View loan schedules & repayment plans")}</div>
      </div>
      <span class="chev" aria-hidden="true">›</span>
    </a>

    ${a.reward_points !== null && a.reward_points !== undefined ? `<a class="card link-card" href="#/rewards">
      <div>
        <div class="eyebrow">Reward points</div>
        <div class="figure" style="font-size:20px">${Number(a.reward_points).toLocaleString("en-IN")} <span class="muted" style="font-family:var(--sans);font-weight:600">pts</span></div>
      </div>
      <span class="pill brand">Redeem ›</span>
    </a>` : ""}

    <section class="card">
      <div class="card-top" style="align-items:center;margin-bottom:4px">
        <h2 class="section">Recent transactions</h2>
        <a class="btn ghost" href="#/activity">See all ›</a>
      </div>
      <div class="list">${(txns.items || []).map(activityRow).join("") || `<div class="empty">No transactions yet.</div>`}</div>
    </section>

    <button class="btn secondary block" type="button" data-launch-voice>
      <svg viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor" stroke-width="2.2"><path d="M22 16.92v3a2 2 0 0 1-2.18 2 19.79 19.79 0 0 1-8.63-3.07 19.5 19.5 0 0 1-6-6 19.79 19.79 0 0 1-3.07-8.67A2 2 0 0 1 4.11 2h3a2 2 0 0 1 2 1.72 12.84 12.84 0 0 0 .7 2.81 2 2 0 0 1-.45 2.11L8.09 9.91a16 16 0 0 0 6 6l1.27-1.27a2 2 0 0 1 2.11-.45 12.84 12.84 0 0 0 2.81.7A2 2 0 0 1 22 16.92z"/></svg>
      Talk to Unhold Support
    </button>`;
}

const txnTitle = (t) => t.label || t.merchant || t.narrative || human(t.code);
function txnCategoryClass(t) {
  if (t.direction === "C") return "credit";
  const c = `${t.code || ""} ${t.type || ""}`.toUpperCase();
  if (c.includes("EMI") || c.includes("LOAN")) return "emi";
  if (c.includes("FEE") || c.includes("CHARGE") || c.includes("GST") || c.includes("INTEREST")) return "fee";
  return "spend";
}

function activityRow(t) {
  const inflow = t.direction === "C";
  const title = txnTitle(t);
  const cls = txnCategoryClass(t);
  return `<div class="item" role="link" tabindex="0" data-txn="${esc(t.entry_id)}">
    <div class="ico ${cls}" aria-hidden="true">${esc(title.slice(0, 2).toUpperCase())}</div>
    <div class="body">
      <div class="name">${esc(title)}</div>
      <div class="meta">${shortDate(t.date)} · ${t.receipt ? "Payment" : t.billed ? "Billed" : "Unbilled"}</div>
    </div>
    <div class="amt" style="color:${inflow ? "var(--emerald)" : "var(--ink)"}">
      ${inflow ? "+" : ""}${money(t.amount_paise)}</div>
  </div>`;
}

function groupByRecency(items) {
  const now = new Date();
  const todayStr = now.toDateString();
  const yest = new Date(now); yest.setDate(now.getDate() - 1);
  const yestStr = yest.toDateString();
  const groups = new Map();
  for (const t of items) {
    const d = t.date ? new Date(t.date) : null;
    let label = "Earlier";
    if (d) {
      if (d.toDateString() === todayStr) label = "Today";
      else if (d.toDateString() === yestStr) label = "Yesterday";
      else label = d.toLocaleDateString("en-IN", { month: "long", year: "numeric" });
    }
    if (!groups.has(label)) groups.set(label, []);
    groups.get(label).push(t);
  }
  return Array.from(groups.entries());
}

async function renderActivity() {
  state.route = "activity";
  setChrome(true);
  const data = await api(`/accounts/${state.account.account_id}/transactions?limit=120`);
  const allItems = data.items || [];
  let activeFilter = "ALL";
  let query = "";

  $("#screen").innerHTML = `
    <div class="card-top" style="align-items:center">
      <h1 class="title">Transactions</h1>
      <span class="pill muted">${allItems.length} entries</span>
    </div>
    <div class="search-wrap">
      <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2"><circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.65" y2="16.65"/></svg>
      <label class="sr-only" for="txn-search">Search transactions</label>
      <input id="txn-search" type="search" placeholder="Search merchant, category or amount…" />
    </div>
    <div class="chips" id="txn-filters" role="tablist" aria-label="Filter transactions">
      ${[["ALL", "All"], ["SPENDS", "Spends"], ["PAYMENTS", "Payments"], ["FEES", "Fees & GST"], ["UNBILLED", "Unbilled"], ["BILLED", "Billed"]]
        .map(([k, lbl]) => `<button type="button" data-f="${k}" class="${k === "ALL" ? "is-active" : ""}">${lbl}</button>`).join("")}
    </div>
    <div class="summary-strip" id="txn-summary"></div>
    <div id="txn-groups"></div>`;

  const paint = () => {
    const filtered = allItems.filter((t) => {
      const cls = txnCategoryClass(t);
      if (activeFilter === "SPENDS" && (t.direction === "C" || cls === "fee")) return false;
      if (activeFilter === "PAYMENTS" && t.direction !== "C") return false;
      if (activeFilter === "FEES" && cls !== "fee") return false;
      if (activeFilter === "UNBILLED" && (t.billed || t.receipt)) return false;
      if (activeFilter === "BILLED" && !t.billed) return false;
      if (query) {
        const hay = `${t.merchant || ""} ${t.narrative || ""} ${t.label || ""} ${t.code} ${t.type} ${(t.amount_paise / 100).toFixed(2)}`.toLowerCase();
        if (!hay.includes(query)) return false;
      }
      return true;
    });
    const debits = filtered.filter((t) => t.direction !== "C").reduce((s, t) => s + (t.amount_paise || 0), 0);
    const credits = filtered.filter((t) => t.direction === "C").reduce((s, t) => s + (t.amount_paise || 0), 0);
    $("#txn-summary").innerHTML = `
      <div class="summary-tile"><div class="k">Total debits (${filtered.filter((t) => t.direction !== "C").length})</div><div class="v">${money(debits)}</div></div>
      <div class="summary-tile"><div class="k">Credits &amp; payments</div><div class="v" style="color:var(--emerald)">+${money(credits)}</div></div>`;
    if (!filtered.length) {
      $("#txn-groups").innerHTML = `<section class="card"><div class="empty">No transactions match this filter.</div></section>`;
      return;
    }
    $("#txn-groups").innerHTML = groupByRecency(filtered).map(([grp, rows]) => `
      <div class="date-group">${esc(grp)}</div>
      <section class="card tight"><div class="list">${rows.map(activityRow).join("")}</div></section>`).join("");
  };

  paint();
  $("#txn-search").addEventListener("input", (e) => { query = e.target.value.trim().toLowerCase(); paint(); });
  $("#txn-filters").addEventListener("click", (e) => {
    const btn = e.target.closest("[data-f]");
    if (!btn) return;
    activeFilter = btn.dataset.f;
    $("#txn-filters").querySelectorAll("button").forEach((b) => b.classList.toggle("is-active", b === btn));
    paint();
  });
}

async function renderTxn(entryId) {
  state.route = "activity";
  setChrome(true);
  const t = await api(`/accounts/${state.account.account_id}/transactions/${encodeURIComponent(entryId)}`);
  const inflow = t.direction === "C";
  const cls = txnCategoryClass(t);
  $("#screen").innerHTML = `
    <a class="btn ghost back" href="#/activity">← Transactions</a>
    <div class="card">
      <div class="card-top" style="align-items:center">
        <div class="ico ${cls}" style="width:46px;height:46px;font-size:15px">${esc(txnTitle(t).slice(0, 2).toUpperCase())}</div>
        ${t.receipt ? `<span class="pill ok">Payment</span>` : t.billed ? `<span class="pill brand">Billed</span>` : `<span class="pill muted">Unbilled</span>`}
      </div>
      <div class="mono" style="font-size:28px;font-weight:800;letter-spacing:-.03em;margin:12px 0 2px;color:${inflow ? "var(--emerald)" : "var(--ink)"}">
        ${inflow ? "+" : ""}${money(t.amount_paise)}</div>
      <div style="font-weight:700;font-size:15px">${esc(txnTitle(t))}</div>
      <div class="muted">${shortDate(t.date)} · ${inflow ? "Reduces what you owe" : "Adds to your balance"}</div>
      <div class="row" style="margin-top:14px"><span class="k">Transaction ID</span><span class="v">#${esc(String(t.number))}</span></div>
      ${!inflow ? `<div class="row"><span class="k">Amount still due</span><span class="v">${money(Math.max(0, t.due_paise))}</span></div>` : ""}
      ${t.receipt ? "" : `<div class="row"><span class="k">Statement</span><span class="v">${t.billed ? (t.bill_number ? `#${esc(String(t.bill_number))}` : "Billed") : "Unbilled"}</span></div>`}
      <div class="row"><span class="k">Category</span><span class="v">${esc(human(t.code))}</span></div>
      <div class="row"><span class="k">Description</span><span class="v" style="font-family:var(--sans);font-weight:500">${esc(t.narrative || "—")}</span></div>
      <div class="row"><span class="k">Posted</span><span class="v">${shortDate(t.posted_at)} ${shortTime(t.posted_at)}</span></div>
    </div>
    ${t.convertible && state.account.emi_offered ? `<a class="btn block" href="#/emi/${esc(t.entry_id)}">Convert to monthly EMI</a>` : ""}
    ${t.disputable ? `<a class="btn secondary block" href="#/dispute/${esc(t.entry_id)}">Report an issue / Dispute</a>` : ""}`;
}

async function renderBills() {
  state.route = "bills";
  setChrome(true);
  const data = await api(`/accounts/${state.account.account_id}/bills`);
  const bills = data.items || [];
  const latest = bills[0] || null;
  const latestPaid = latest && isPaid(latest.status);
  const latestOverdue = latest && latest.status.startsWith("OVERDUE") && !latestPaid;
  const latestPct = latest && latest.total_paise > 0
    ? Math.min(100, Math.round((latest.paid_paise || 0) * 100 / latest.total_paise)) : (latestPaid ? 100 : 0);

  $("#screen").innerHTML = `
    <div class="card-top" style="align-items:center">
      <h1 class="title">Bills &amp; Statements</h1>
      <span class="pill muted">${bills.length} ${bills.length === 1 ? "bill" : "bills"}</span>
    </div>
    ${latest ? `<section class="card ${latestOverdue ? "is-overdue" : ""}">
      <div class="card-top">
        <div>
          <div class="eyebrow">Latest statement · #${esc(String(latest.number))}</div>
          <div class="figure">${money(latest.total_paise)}</div>
          <div class="muted">Billed ${shortDate(latest.statement_date)} · Due ${shortDate(latest.due_date)}</div>
        </div>
        ${pill(latest.status)}
      </div>
      <div class="prog-track"><div class="prog-fill ${latestPaid ? "ok" : latestOverdue ? "bad" : ""}" style="width:${latestPct}%"></div></div>
      <div class="prog-meta"><span>Paid ${money(latest.paid_paise || 0)}</span><span>Min due ${money(latest.minimum_paise)}</span></div>
      <div class="btn-row">
        ${latestPaid
          ? `<a class="btn secondary block" href="#/bills/${esc(latest.bill_id)}">View details</a>`
          : `<a class="btn block" href="#/pay">Pay now</a>`}
        <button class="btn secondary block" type="button" data-pdf="${esc(latest.bill_id)}" data-pdf-name="${esc(String(latest.number))}">Download PDF</button>
      </div>
    </section>` : ""}
    <section class="card">
      <h2 class="section" style="margin-bottom:6px">Statement history</h2>
      <div class="list">
        ${bills.map((b) => {
          const paid = isPaid(b.status);
          return `<div class="item" role="link" tabindex="0" data-bill="${esc(b.bill_id)}">
            <div class="ico ${paid ? "credit" : "spend"}">${esc(new Date(b.statement_date).toLocaleDateString("en-IN", { month: "short" }).toUpperCase())}</div>
            <div class="body">
              <div class="name">Statement #${esc(String(b.number))}</div>
              <div class="meta">Due ${shortDate(b.due_date)} · ${esc(statusWord(b.status))}</div>
            </div>
            <div style="text-align:right">
              <div class="amt">${money(b.total_paise)}</div>
              <div style="margin-top:3px">${pill(b.status)}</div>
            </div>
          </div>`;
        }).join("") || `<div class="empty">No statements generated yet.</div>`}
      </div>
    </section>`;
}

async function renderBill(billId) {
  state.route = "bills";
  setChrome(true);
  const b = await api(`/accounts/${state.account.account_id}/bills/${encodeURIComponent(billId)}`);
  const segs = [
    ["Purchases", b.purchases_paise || 0, "#1b4dff"],
    ["Fees", b.fees_paise || 0, "#d97706"],
    ["Interest", b.interest_paise || 0, "#dc2626"],
    ["GST", b.taxes_paise || 0, "#6d28d9"],
  ].filter(([, v]) => v > 0);
  const segTotal = segs.reduce((s, [, v]) => s + v, 0);
  $("#screen").innerHTML = `
    <a class="btn ghost back" href="#/bills">← Bills</a>
    <div class="card">
      <div class="card-top">
        <div>
          <div class="eyebrow">Statement #${esc(String(b.number))}</div>
          <div class="figure" style="font-size:28px">${money(b.total_paise)}</div>
          <div class="muted">${shortDate(b.statement_date)} · Due ${shortDate(b.due_date)}</div>
        </div>
        ${pill(b.status)}
      </div>
      ${segTotal > 0 ? `
        <div class="stack-bar" aria-label="Bill breakdown">
          ${segs.map(([lbl, v, col]) => `<div class="stack-seg" style="width:${Math.max(4, Math.round(v * 100 / segTotal))}%;background:${col}" title="${lbl}: ${money(v)}"></div>`).join("")}
        </div>
        <div class="stack-legend">${segs.map(([lbl, v, col]) => `<span><i style="background:${col}"></i>${lbl} ${money(v)}</span>`).join("")}</div>` : ""}
      <div class="row" style="margin-top:12px"><span class="k">Minimum due</span><span class="v">${money(b.minimum_paise)}</span></div>
      <div class="row"><span class="k">Amount paid</span><span class="v" style="color:var(--emerald)">${money(b.paid_paise)}</span></div>
      <div class="row"><span class="k">Previous balance</span><span class="v">${money(b.previous_paise)}</span></div>
      ${segs.map(([k, v]) => `<div class="row"><span class="k">${k}</span><span class="v">${money(v)}</span></div>`).join("")}
      <div class="btn-row">
        ${isPaid(b.status) ? "" : `<a class="btn block" href="#/pay">Pay this bill</a>`}
        <button class="btn secondary block" type="button" style="${isPaid(b.status) ? "grid-column:span 2" : ""}" data-pdf="${esc(b.bill_id)}" data-pdf-name="${esc(String(b.number))}">Download PDF</button>
      </div>
    </div>
    <section class="card">
      <h2 class="section">Statement line items</h2>
      <div class="list" style="margin-top:6px">
        ${(b.lines || []).map((l) => `<div class="item static">
          <div class="body"><div class="name">${esc(l.description || human(l.component))}</div>
            <div class="meta">${human(l.component)}</div></div>
          <div class="amt">${money(l.amount_paise)}</div></div>`).join("")
          || `<div class="empty">No line items.</div>`}
      </div>
    </section>`;
}

async function renderLoans() {
  state.route = "home";
  setChrome(true);
  const data = await api(`/accounts/${state.account.account_id}/loans`);
  const items = data.items || [];
  const active = items.filter((l) => l.status === "ACTIVE");
  const totalOut = active.reduce((s, l) => s + (l.outstanding_paise || 0), 0);
  const totalEmi = active.reduce((s, l) => s + (l.emi_paise || 0), 0);

  $("#screen").innerHTML = `
    <a class="btn ghost back" href="#/home">← Home</a>
    <h1 class="title">Loans &amp; EMI Hub</h1>
    <section class="balance" style="background:radial-gradient(circle at 90% 10%, rgba(109,40,217,.45) 0%, transparent 50%), linear-gradient(155deg, #0b1120 0%, #191d3a 100%)">
      <div class="label">Active loan principal</div>
      <div class="amount">${money(totalOut)}</div>
      <div class="split">
        <div><span>Active loans</span><strong>${active.length}</strong></div>
        <div><span>Monthly EMI</span><strong>${money(totalEmi)}</strong></div>
      </div>
    </section>
    ${!state.account.emi_offered ? "" : `<a class="gateway-card" href="#/emi">
      <div class="gateway-ico" aria-hidden="true">÷</div>
      <div class="gateway-body">
        <div class="gateway-title">Convert a purchase to EMI</div>
        <div class="gateway-sub">Turn eligible big spends into easy monthly instalments</div>
      </div>
      <span class="chev" aria-hidden="true">›</span>
    </a>`}
    <section class="card">
      <h2 class="section" style="margin-bottom:6px">Your loans</h2>
      <div class="list">
        ${items.map((l) => {
          const paidAmt = Math.max(0, (l.principal_paise || 0) - (l.outstanding_paise || 0));
          const pct = l.principal_paise ? Math.min(100, Math.round(paidAmt * 100 / l.principal_paise)) : 0;
          return `<div class="item" role="link" tabindex="0" data-loan="${esc(l.loan_id)}" style="flex-direction:column;align-items:stretch;gap:8px">
            <div style="display:flex;align-items:center;gap:12px">
              <div class="ico emi">EMI</div>
              <div class="body">
                <div class="name">${human(l.type)} · ${l.tenure_months}m</div>
                <div class="meta">${money(l.emi_paise)}/mo · ${(l.roi_bp / 100).toFixed(2)}% p.a.</div>
              </div>
              <div style="text-align:right">
                <div class="amt">${money(l.outstanding_paise)}</div>
                <div style="margin-top:3px">${pill(l.status)}</div>
              </div>
            </div>
            <div class="prog-track" style="margin-top:0"><div class="prog-fill violet" style="width:${pct}%"></div></div>
            <div class="prog-meta" style="margin-top:0"><span>${pct}% principal repaid</span><span>Original ${money(l.principal_paise)}</span></div>
          </div>`;
        }).join("") || `<div class="empty">No loans on this account yet.</div>`}
      </div>
    </section>`;
}

async function renderLoan(loanId) {
  state.route = "home";
  setChrome(true);
  const l = await api(`/accounts/${state.account.account_id}/loans/${encodeURIComponent(loanId)}`);
  state.schedule = l.schedule || [];
  state.loanId = l.loan_id;
  const paidCount = state.schedule.filter((i) => isPaid(i.status)).length;
  const pct = state.schedule.length ? Math.round(paidCount * 100 / state.schedule.length) : 0;
  $("#screen").innerHTML = `
    <a class="btn ghost back" href="#/loans">← Loans &amp; EMI</a>
    <div class="card">
      <div class="card-top"><div class="eyebrow">${esc(human(l.type))} · #${esc(String(l.number))}</div>${pill(l.status)}</div>
      <div class="figure" style="font-size:28px;margin-top:6px">${money(l.outstanding_paise)}</div>
      <div class="muted">outstanding principal</div>
      <div class="prog-track"><div class="prog-fill violet" style="width:${pct}%"></div></div>
      <div class="prog-meta"><span>${paidCount} of ${state.schedule.length} EMIs paid</span><span>${pct}% complete</span></div>
      <div class="row" style="margin-top:12px"><span class="k">Original principal</span><span class="v">${money(l.principal_paise)}</span></div>
      <div class="row"><span class="k">Monthly EMI</span><span class="v">${money(l.emi_paise)}</span></div>
      <div class="row"><span class="k">Interest rate</span><span class="v">${(l.roi_bp / 100).toFixed(2)}% p.a.</span></div>
      <div class="row"><span class="k">Total interest</span><span class="v">${money(l.total_interest_paise)}</span></div>
      <div class="row"><span class="k">First EMI</span><span class="v">${shortDate(l.first_emi_on)}</span></div>
    </div>
    <section class="card">
      <h2 class="section">Repayment timeline</h2>
      <div class="list" style="margin-top:6px">
        ${state.schedule.map((i, n) => {
          const done = isPaid(i.status);
          const billed = i.status === "POSTED";
          return `<div class="emi-row" role="link" tabindex="0" data-emi-index="${n}">
            <div class="emi-dot ${done ? "ok" : billed ? "brand" : ""}">${done ? "✓" : i.installment_no}</div>
            <div class="body"><div class="name">${money(i.total_paise)}</div>
              <div class="meta">EMI ${i.installment_no} · Due ${shortDate(i.due_date)}</div></div>
            ${pill(i.status)}
          </div>`;
        }).join("") || `<div class="empty">No schedule.</div>`}
      </div>
    </section>`;
}

function renderEmi(index) {
  const i = (state.schedule || [])[Number(index)];
  if (!i) { toast("EMI not found", "error"); return; }
  $("#screen").innerHTML = `
    <a class="btn ghost back" href="#/loans/${esc(state.loanId || "")}">← Loan</a>
    <div class="card">
      <div class="eyebrow">EMI ${i.installment_no}</div>
      <h1 class="title" style="margin:4px 0">${money(i.total_paise)}</h1>
      <div class="muted">Due ${shortDate(i.due_date)} · ${esc(statusWord(i.status))}</div>
      <div class="row" style="margin-top:12px"><span class="k">EMI ID</span><span class="v">#${esc(String(i.number))}</span></div>
      <div class="row"><span class="k">Principal</span><span class="v">${money(i.principal_paise)}</span></div>
      <div class="row"><span class="k">Interest</span><span class="v">${money(i.interest_paise)}</span></div>
      <div class="row"><span class="k">GST</span><span class="v">${money(i.gst_paise)}</span></div>
      <div class="row"><span class="k">Total</span><span class="v">${money(i.total_paise)}</span></div>
    </div>`;
}

async function renderRewards() {
  state.route = "home";
  setChrome(true);
  const r = await api(`/accounts/${state.account.account_id}/rewards`);
  $("#screen").innerHTML = `
    <a class="btn ghost back" href="#/home">← Home</a>
    <section class="card">
      <div class="eyebrow">Reward points</div>
      <div class="figure">${Number(r.points).toLocaleString("en-IN")} pts</div>
      <div class="muted">Worth ${money(r.value_paise)}${r.min_redemption_points ? ` · redeem from ${r.min_redemption_points} pts` : ""}</div>
      ${r.offered === false ? "" : r.points >= (r.min_redemption_points || 1) ? `
      <form id="redeem-form" style="margin-top:12px" novalidate>
        <div class="field"><label for="redeem-pts">Points to redeem</label>
          <input id="redeem-pts" inputmode="numeric" value="${r.points}" autocomplete="off" /></div>
        <div class="hint" id="redeem-worth" style="text-align:left;margin-top:6px"></div>
        <button class="btn block" style="margin-top:10px" type="submit" id="redeem-btn">Redeem as statement credit</button>
      </form>` : `<p class="note">You can redeem once you have ${Number(r.min_redemption_points).toLocaleString("en-IN")} points.</p>`}
    </section>
    <section class="card"><h2 class="section">History</h2><div class="list" style="margin-top:6px">
      ${(r.items || []).map((e) => `<div class="item static">
        <div class="body"><div class="name">${esc(e.narrative || human(e.type))}</div>
          <div class="meta">${shortDate(e.at)} · ${esc(human(e.type))}</div></div>
        <div class="amt" style="color:${e.points >= 0 ? "var(--emerald)" : "var(--ink)"}">${e.points >= 0 ? "+" : ""}${e.points} pts</div>
      </div>`).join("") || `<div class="empty">No points yet. You earn points on purchases.</div>`}
    </div></section>`;
  const form = $("#redeem-form");
  if (!form) return;
  const perPoint = r.points ? r.value_paise / r.points : 0;
  const pts = () => (/^\d+$/.test($("#redeem-pts").value.trim()) ? Number($("#redeem-pts").value.trim()) : NaN);
  const paint = () => {
    const n = pts();
    $("#redeem-worth").textContent = Number.isFinite(n) && n > 0
      ? `Worth about ${money(Math.floor(n * perPoint))} off your outstanding.` : "";
  };
  $("#redeem-pts").addEventListener("input", paint); paint();
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const n = pts();
    const min = r.min_redemption_points || 1;
    if (!(n >= min) || n > r.points) { toast(`Enter between ${min} and ${r.points} points.`, "error"); return; }
    await once($("#redeem-btn"), async (key) => {
      await api(`/accounts/${state.account.account_id}/rewards/redeem`, { method: "POST", idem: key, body: { points: n } });
      await refreshAccounts().catch(() => {});
      toast(`${n.toLocaleString("en-IN")} points redeemed as a statement credit.`);
      await renderRewards();
    });
  });
}

/* ---------------- pay ---------------- */
async function renderPay() {
  state.route = "home";
  setChrome(true);
  await refreshAccounts();
  const a = state.account;
  const due = a.next_due && !isPaid(a.next_due.status) ? a.next_due : null;
  const owed = Math.max(0, a.outstanding_paise);
  if (!owed) {
    $("#screen").innerHTML = `<a class="btn ghost back" href="#/home">← Home</a>
      <section class="card"><h1 class="title">Nothing to pay</h1>
      <p class="muted" style="margin:8px 0 0">You don't owe anything right now.</p></section>`;
    return;
  }
  const cap = (v) => Math.min(owed, Math.max(0, v));
  const options = [];
  if (due) {
    const min = cap(due.minimum_due_paise - due.paid_paise);
    const stmt = cap(due.total_due_paise - due.paid_paise);
    if (min > 0 && min < stmt) options.push(["min", "Minimum due", min, `Due ${shortDate(due.due_date)}`]);
    if (stmt > 0) options.push(["stmt", "Statement balance", stmt, `Statement #${due.number}`]);
  }
  // Paying off a whole loan is a foreclosure, with its own terms; support handles that.
  const loanOnly = a.product_type === "PERSONAL_LOAN";
  if (!loanOnly && !options.some(([, , v]) => v === owed)) options.push(["all", "Total outstanding", owed, "Includes unbilled spends"]);
  const preferred = Math.max(0, options.findIndex(([k]) => k === "stmt"));
  $("#screen").innerHTML = `
    <a class="btn ghost back" href="#/home">← Home</a>
    <h1 class="title">Pay</h1>
    <form id="pay-form" class="card" novalidate>
      <fieldset class="choices">
        <legend class="sr-only">How much to pay</legend>
        ${options.map(([k, label, v, meta], n) => `<label class="choice">
          <input type="radio" name="amt" value="${v}" ${n === preferred ? "checked" : ""} />
          <span class="body"><span class="name">${esc(label)}</span><span class="meta">${esc(meta)}</span></span>
          <span class="amt">${money(v)}</span></label>`).join("")}
        <label class="choice">
          <input type="radio" name="amt" value="custom" ${options.length ? "" : "checked"} />
          <span class="body"><span class="name">Another amount</span>
            <span class="meta">Up to ${money(owed)}${loanOnly ? " · paying off the loan early? Call support" : ""}</span></span>
        </label>
      </fieldset>
      <div class="field" id="custom-box" hidden style="margin-top:10px">
        <label for="custom-amt">Amount in ₹</label>
        <input id="custom-amt" inputmode="decimal" placeholder="0.00" autocomplete="off" />
      </div>
      <button class="btn block" type="submit" id="pay-btn">Pay</button>
    </form>`;
  const form = $("#pay-form");
  const amount = () => {
    const pick = form.querySelector("input[name=amt]:checked")?.value;
    if (pick !== "custom") return Number(pick);
    const rupees = $("#custom-amt").value.replace(/[,₹\s]/g, "");
    return /^\d+(\.\d{1,2})?$/.test(rupees) ? Math.round(Number(rupees) * 100) : NaN;
  };
  const paint = () => {
    $("#custom-box").hidden = form.querySelector("input[name=amt]:checked")?.value !== "custom";
    const v = amount();
    $("#pay-btn").textContent = Number.isFinite(v) && v > 0 ? `Pay ${money(v)}` : "Pay";
  };
  form.addEventListener("change", paint);
  $("#custom-amt").addEventListener("input", paint);
  paint();
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const v = amount();
    if (!Number.isFinite(v) || v <= 0) { toast("Enter an amount, like 500 or 1250.50.", "error"); $("#custom-amt").focus(); return; }
    if (v > owed) { toast(`You can pay up to ${money(owed)}.`, "error"); return; }
    renderGateway(a, v);
  });
}

/* A stand-in for the bank's payment gateway: pick how to pay, then approve it,
   or make it fail to see what a declined payment looks like. No money moves. */
function renderGateway(a, amount) {
  const methods = [["UPI", "UPI", "Pay from any UPI app"], ["DEBIT_CARD", "Debit card", "Visa, Mastercard or RuPay"],
                   ["NETBANKING", "Net banking", "Log in to your bank"]];
  $("#screen").innerHTML = `
    <section class="gateway" aria-label="Payment gateway">
      <div class="gateway-head"><span>Unhold Pay</span><span class="pill muted">Simulated</span></div>
      <div class="muted">Paying Unhold · account #${esc(String(a.number))}</div>
      <div class="figure" style="font-size:28px">${money(amount)}</div>
      <fieldset class="choices" style="margin-top:12px">
        <legend class="eyebrow" style="margin-bottom:6px">Pay with</legend>
        ${methods.map(([v, label, meta], n) => `<label class="choice">
          <input type="radio" name="method" value="${v}" ${n === 0 ? "checked" : ""} />
          <span class="body"><span class="name">${label}</span><span class="meta">${meta}</span></span></label>`).join("")}
      </fieldset>
      <p class="note">This is a simulation: no app opens and no money leaves any account.</p>
      <button class="btn block" type="button" id="gw-approve">Approve ${money(amount)}</button>
      <button class="btn secondary block" type="button" id="gw-decline" style="margin-top:10px">Simulate a failed payment</button>
      <button class="btn ghost block" type="button" data-retry style="margin-top:6px">Cancel</button>
    </section>`;
  const method = () => document.querySelector("input[name=method]:checked")?.value || "UPI";
  $("#gw-decline").addEventListener("click", () => {
    $("#screen").innerHTML = `
      <section class="card done" role="alert">
        <div class="done-mark fail" aria-hidden="true">!</div>
        <h1 class="title">Payment didn't go through</h1>
        <p class="muted">Your bank declined it, so no money was taken and nothing changed on your account.</p>
      </section>
      <button class="btn block" type="button" data-retry>Try again</button>
      <a class="btn secondary block" href="#/home">Back to home</a>`;
  });
  $("#gw-approve").addEventListener("click", (e) => once(e.currentTarget, async (key) => {
    const r = await api(`/accounts/${a.account_id}/payments`, { method: "POST", idem: key,
      body: { amount_paise: amount, method: method() } });
    await refreshAccounts().catch(() => {});
    $("#screen").innerHTML = `
      <section class="card done" role="status">
        <div class="done-mark" aria-hidden="true">✓</div>
        <h1 class="title">Payment received</h1>
        <div class="figure">${money(r.amount_paise)}</div>
        <div class="row" style="margin-top:12px"><span class="k">Reference</span><span class="v">${esc(r.reference)}</span></div>
        <div class="row"><span class="k">Paid with</span><span class="v">${esc(r.method_label || "")}</span></div>
        <div class="row"><span class="k">Still outstanding</span><span class="v">${money(r.outstanding_paise)}</span></div>
        <div class="row"><span class="k">Paid at</span><span class="v">${shortDate(r.paid_at)} ${shortTime(r.paid_at)}</span></div>
      </section>
      <a class="btn block" href="#/home">Done</a>`;
  }));
}

/* ---------------- cards ---------------- */
const CONTROL_GROUPS = [
  ["In India", [["domestic_pos", "Shop in stores"], ["domestic_ecom", "Shop online"],
                ["domestic_contactless", "Tap to pay"], ["domestic_atm", "ATM cash"]]],
  ["Abroad", [["international_pos", "Shop in stores"], ["international_ecom", "Shop online"],
              ["international_contactless", "Tap to pay"], ["international_atm", "ATM cash"]]],
  ["Other", [["upi_enabled", "UPI payments"]]],
];

function cardState(c) {
  if (!c.usable) return ["Blocked", "muted"];
  if (c.held_by_bank) return ["On hold", "bad"];
  if (c.frozen) return ["Frozen", "warn"];
  if (c.status === "ISSUED") return ["Not activated", "brand"];
  return ["Active", "ok"];
}

async function renderCard() {
  state.route = "home";
  setChrome(true);
  const data = await api(`/accounts/${state.account.account_id}/cards`);
  const live = (data.items || []).filter((c) => c.usable);
  const old = (data.items || []).filter((c) => !c.usable);
  $("#screen").innerHTML = `
    <a class="btn ghost back" href="#/home">← Home</a>
    <h1 class="title">Card</h1>
    ${live.map(cardBlock).join("") || `<section class="card"><p class="muted" style="margin:0">There's no active card on this account.</p></section>`}
    ${old.length ? `<details class="card"><summary>Old cards (${old.length})</summary><div class="list" style="margin-top:6px">
      ${old.map((c) => `<div class="item static"><div class="ico">${esc(c.network.slice(0, 2))}</div>
        <div class="body"><div class="name">•••• ${esc(c.last4)}</div><div class="meta">Expires ${esc(c.expiry)}</div></div>
        <span class="pill muted">Blocked</span></div>`).join("")}</div></details>` : ""}`;
}

function cardBlock(c) {
  const [word, tone] = cardState(c);
  return `<section class="card" data-card="${esc(c.card_id)}">
    <div class="plastic ${c.frozen || c.held_by_bank ? "is-frozen" : ""}">
      <div class="plastic-top"><span>Unhold</span><span>${esc(c.network)}</span></div>
      <div class="plastic-num mono">•••• •••• •••• ${esc(c.last4)}</div>
      <div class="plastic-foot"><span>${esc(c.name)}</span><span class="mono">${esc(c.expiry)}</span></div>
    </div>
    <div class="card-top" style="margin-top:12px;align-items:center">
      <div><div class="name" style="font-weight:700">${esc(human(c.variant))} · ${esc(human(c.category))}</div>
        <div class="muted">${c.replaces ? "Replacement card" : "Card"} ending ${esc(c.last4)}</div></div>
      <span class="pill ${tone}">${esc(word)}</span>
    </div>
    ${c.held_by_bank ? `<p class="note bad">The bank has put this card on hold. Call support to find out why and lift it.</p>` : ""}
    <label class="switch-row">
      <span><span class="name">Freeze card</span><span class="meta">Stops new payments until you unfreeze it</span></span>
      <input type="checkbox" role="switch" data-freeze="${esc(c.card_id)}" ${c.frozen ? "checked" : ""} ${c.held_by_bank && !c.frozen ? "disabled" : ""} />
    </label>
    ${CONTROL_GROUPS.map(([group, rows]) => `<h2 class="section" style="margin-top:14px;font-size:13px">${group}</h2>
      ${rows.map(([field, label]) => `<label class="switch-row">
        <span class="name">${label}</span>
        <input type="checkbox" role="switch" data-control="${field}" data-card-id="${esc(c.card_id)}"
          data-label="${esc(group === "Other" ? label : `${label} (${group.toLowerCase().replace("in india", "India")})`)}" ${c.controls[field] ? "checked" : ""} />
      </label>`).join("")}`).join("")}
    <a class="switch-row link-row" href="#/card-pin/${esc(c.card_id)}">
      <span><span class="name">Card PIN</span><span class="meta">${c.pin_locked ? "Locked after wrong tries · call support to reset"
        : c.pin_set ? `Set ${shortDate(c.pin_set_at)}` : "Not set yet"}</span></span>
      <span class="btn ghost">${c.pin_locked ? "Details" : c.pin_set ? "Change" : "Set PIN"}</span>
    </a>
    <a class="btn secondary block danger-text" style="margin-top:14px" href="#/card-report/${esc(c.card_id)}">Report lost or stolen</a>
  </section>`;
}

async function toggleFreeze(input) {
  const want = input.checked;
  input.disabled = true;
  try {
    await api(`/cards/${encodeURIComponent(input.dataset.freeze)}/${want ? "freeze" : "unfreeze"}`,
      { method: "POST", idem: newKey() });
    toast(want ? "Card frozen. New payments will be declined." : "Card unfrozen.");
    await renderCard();
  } catch (err) {
    input.checked = !want; input.disabled = false;
    if (err.code === "CONSUMER_UNAUTHORISED") return signOut("Your session ended. Sign in again.");
    toast(err.message, "error");
  }
}

async function toggleControl(input) {
  const want = input.checked;
  input.disabled = true;
  try {
    await api(`/cards/${encodeURIComponent(input.dataset.cardId)}/controls`, { method: "PATCH",
      body: { [input.dataset.control]: want } });
    toast(`${input.dataset.label} turned ${want ? "on" : "off"}.`);
  } catch (err) {
    input.checked = !want;
    if (err.code === "CONSUMER_UNAUTHORISED") return signOut("Your session ended. Sign in again.");
    toast(err.message, "error");
  } finally { input.disabled = false; }
}

async function renderCardReport(cardId) {
  state.route = "home";
  setChrome(true);
  const data = await api(`/accounts/${state.account.account_id}/cards`);
  const c = (data.items || []).find((x) => x.card_id === cardId && x.usable);
  if (!c) { location.hash = "#/card"; return; }
  $("#screen").innerHTML = `
    <a class="btn ghost back" href="#/card">← Card</a>
    <h1 class="title">Report card ending ${esc(c.last4)}</h1>
    <form id="report-form" class="card" novalidate>
      <fieldset class="choices"><legend class="eyebrow" style="margin-bottom:6px">What happened?</legend>
        ${[["LOST", "I lost it"], ["STOLEN", "It was stolen"], ["DAMAGED", "It's damaged"]].map(([v, l]) =>
          `<label class="choice"><input type="radio" name="reason" value="${v}" /><span class="body"><span class="name">${l}</span></span></label>`).join("")}
      </fieldset>
      <label class="switch-row" style="margin-top:8px">
        <span><span class="name">Send me a new card</span><span class="meta">Same account and limit, a new number</span></span>
        <input type="checkbox" role="switch" id="replace" checked />
      </label>
      <p class="note bad">This blocks the card for good. It can't be undone. Payments already made aren't affected.</p>
      <button class="btn block danger" type="submit" id="report-btn">Block this card</button>
    </form>`;
  $("#report-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const reason = e.target.querySelector("input[name=reason]:checked")?.value;
    if (!reason) { toast("Choose what happened to the card.", "error"); return; }
    await once($("#report-btn"), async (key) => {
      const r = await api(`/cards/${encodeURIComponent(cardId)}/report`, { method: "POST", idem: key,
        body: { reason, replace: $("#replace").checked } });
      $("#screen").innerHTML = `
        <section class="card done" role="status">
          <div class="done-mark" aria-hidden="true">✓</div>
          <h1 class="title">Card blocked</h1>
          <p class="muted">The card ending ${esc(r.blocked.last4)} can't be used any more.</p>
          ${r.replacement ? `<div class="row"><span class="k">New card</span><span class="v">•••• ${esc(r.replacement.last4)}</span></div>
            <div class="row"><span class="k">Expires</span><span class="v">${esc(r.replacement.expiry)}</span></div>` : ""}
        </section>
        <a class="btn block" href="#/card">Back to card</a>`;
    });
  });
}

async function renderCardPin(cardId) {
  state.route = "home";
  setChrome(true);
  const data = await api(`/accounts/${state.account.account_id}/cards`);
  const c = (data.items || []).find((x) => x.card_id === cardId && x.usable);
  if (!c) { location.hash = "#/card"; return; }
  const pinInput = (id, label) => `<div class="field" style="margin-top:10px">
      <label for="${id}">${label}</label>
      <input id="${id}" class="pin-input" type="password" inputmode="numeric" pattern="[0-9]*"
        maxlength="4" autocomplete="off" placeholder="••••" />
    </div>`;
  $("#screen").innerHTML = `
    <a class="btn ghost back" href="#/card">← Card</a>
    <h1 class="title">${c.pin_set ? "Change" : "Set"} PIN · card ending ${esc(c.last4)}</h1>
    ${c.pin_locked ? `<section class="card"><p class="note bad" style="margin:0">PIN changes are locked after too many wrong tries.
      Call support and ask them to reset your PIN, then set a new one here.</p>
      <a class="btn block" style="margin-top:12px" href="#/support">Call support</a></section>` : `
    <form id="pin-form" class="card" novalidate>
      ${c.pin_set ? pinInput("pin-current", "Current PIN") : ""}
      ${pinInput("pin-new", "New 4-digit PIN")}
      ${pinInput("pin-again", "New PIN again")}
      <p class="note">Avoid easy PINs like 1111 or 1234. Never share your PIN, not even with the bank.</p>
      <button class="btn block" type="submit" id="pin-btn">${c.pin_set ? "Change PIN" : "Set PIN"}</button>
    </form>`}`;
  const form = $("#pin-form");
  if (!form) return;
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const val = (id) => ($(`#${id}`)?.value || "").replace(/\D/g, "");
    const pin = val("pin-new");
    if (c.pin_set && val("pin-current").length !== 4) { toast("Enter your current 4-digit PIN.", "error"); $("#pin-current").focus(); return; }
    if (pin.length !== 4) { toast("Enter a 4-digit PIN.", "error"); $("#pin-new").focus(); return; }
    if (pin !== val("pin-again")) { toast("The two new PINs don't match.", "error"); $("#pin-again").value = ""; $("#pin-again").focus(); return; }
    await once($("#pin-btn"), async () => {
      try {
        await api(`/cards/${encodeURIComponent(cardId)}/pin`, { method: "PUT",
          body: { pin, current_pin: c.pin_set ? val("pin-current") : null } });
      } catch (err) {
        form.querySelectorAll("input").forEach((i) => { i.value = ""; });
        if (err.code === "PIN_LOCKED") { await renderCardPin(cardId); }
        throw err;
      }
      toast(c.pin_set ? "PIN changed." : "PIN set.");
      location.hash = "#/card";
    });
  });
}

/* ---------------- disputes and requests ---------------- */
const DISPUTE_REASONS = [
  ["NOT_RECOGNISED", "I don't recognise this transaction"],
  ["CHARGED_TWICE", "I was charged more than once"],
  ["NOT_RECEIVED", "I didn't receive the goods or service"],
  ["WRONG_AMOUNT", "The amount is wrong"],
  ["REFUND_NOT_RECEIVED", "I was promised a refund that never came"],
  ["CANCELLED", "I cancelled but was still charged"],
];

async function renderDispute(entryId) {
  state.route = "activity";
  setChrome(true);
  const t = await api(`/accounts/${state.account.account_id}/transactions/${encodeURIComponent(entryId)}`);
  if (!t.disputable) { toast("This transaction can't be disputed.", "error"); location.hash = `#/activity/${entryId}`; return; }
  $("#screen").innerHTML = `
    <a class="btn ghost back" href="#/activity/${esc(entryId)}">← Transaction</a>
    <h1 class="title">Dispute</h1>
    <div class="card tight"><div class="card-top"><div><div class="name" style="font-weight:700">${esc(txnTitle(t))}</div>
      <div class="muted">${shortDate(t.date)} · #${esc(String(t.number))}</div></div>
      <div class="figure" style="font-size:16px;margin:0">${money(t.amount_paise)}</div></div></div>
    <form id="dispute-form" class="card" novalidate>
      <fieldset class="choices"><legend class="eyebrow" style="margin-bottom:6px">What's wrong?</legend>
        ${DISPUTE_REASONS.map(([v, l]) => `<label class="choice"><input type="radio" name="reason" value="${v}" />
          <span class="body"><span class="name">${esc(l)}</span></span></label>`).join("")}
      </fieldset>
      <div class="field" style="margin-top:10px">
        <label for="dispute-amt">Amount to dispute (₹)</label>
        <input id="dispute-amt" inputmode="decimal" value="${(t.amount_paise / 100).toFixed(2)}" autocomplete="off" />
      </div>
      <div class="field" style="margin-top:10px">
        <label for="dispute-note">Anything else we should know? (optional)</label>
        <textarea id="dispute-note" rows="3" maxlength="300"></textarea>
      </div>
      <p class="note">The disputed amount is put on hold, so you won't pay interest on it while we look into it.
        We'll update you under Requests.</p>
      <button class="btn block" type="submit" id="dispute-btn">Raise dispute</button>
    </form>`;
  $("#dispute-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const reason = e.target.querySelector("input[name=reason]:checked")?.value;
    if (!reason) { toast("Choose what's wrong with the transaction.", "error"); return; }
    const raw = $("#dispute-amt").value.replace(/[,₹\s]/g, "");
    const paise = /^\d+(\.\d{1,2})?$/.test(raw) ? Math.round(Number(raw) * 100) : NaN;
    if (!(paise > 0) || paise > t.amount_paise) { toast(`Enter an amount up to ${money(t.amount_paise)}.`, "error"); $("#dispute-amt").focus(); return; }
    await once($("#dispute-btn"), async (key) => {
      await api(`/accounts/${state.account.account_id}/transactions/${encodeURIComponent(entryId)}/dispute`,
        { method: "POST", idem: key, body: { reason, amount_paise: paise,
          details: $("#dispute-note").value.trim() || null } });
      toast("Dispute raised. Track it under Requests.");
      location.hash = "#/requests";
    });
  });
}

const REQUEST_STATUS = {
  OPEN: ["Open", "brand"], IN_PROGRESS: ["In progress", "brand"], PENDING: ["Pending", "warn"],
  ASSIGNED: ["In progress", "brand"], ESCALATED: ["Escalated", "warn"],
  RESOLVED: ["Resolved", "ok"], CLOSED: ["Closed", "muted"], REJECTED: ["Declined", "muted"],
  MERCHANT_LIABLE: ["Resolved for you", "ok"], CUSTOMER_LIABLE: ["Charge stands", "muted"],
  CANCELLED: ["Cancelled", "muted"],
};
const requestPill = (s) => {
  const [label, tone] = REQUEST_STATUS[s] || [human(s), "muted"];
  return `<span class="pill ${tone}">${esc(label)}</span>`;
};

async function renderRequests() {
  state.route = "home";
  setChrome(true);
  const data = await api(`/accounts/${state.account.account_id}/requests`);
  $("#screen").innerHTML = `
    <a class="btn ghost back" href="#/home">← Home</a>
    <h1 class="title">Requests</h1>
    <section class="card"><div class="list">
      ${(data.items || []).map((r) => `<div class="item static req">
        <div class="body">
          <div class="name">${esc(r.kind === "DISPUTE" ? `Dispute · ${money(r.amount_paise)}` : r.title)}</div>
          <div class="meta">${esc(r.kind === "DISPUTE" ? (r.detail || "") : human(r.detail))}</div>
          <div class="meta">Raised ${shortDate(r.opened_at)}${r.closed_at ? ` · closed ${shortDate(r.closed_at)}` : r.due_at ? ` · expected by ${shortDate(r.due_at)}` : ""}</div>
          ${r.outcome && r.closed_at ? `<div class="meta">${esc(r.outcome)}</div>` : ""}
        </div>
        ${requestPill(r.status)}
      </div>`).join("") || `<div class="empty">No requests yet. Disputes you raise and requests you make on a call show here.</div>`}
    </div></section>`;
}

/* ---------------- EMI conversion ---------------- */
async function renderEmiOffers() {
  state.route = "loans";
  setChrome(true);
  const o = await api(`/accounts/${state.account.account_id}/emi-offers`);
  $("#screen").innerHTML = `
    <a class="btn ghost back" href="#/loans">← Loans</a>
    <h1 class="title">Convert to EMI</h1>
    ${!o.eligible ? `<section class="card"><p class="muted" style="margin:0">${esc(o.message)}</p></section>` : `
    <p class="muted" style="margin:0">Pay a big purchase back in monthly instalments. Purchases from
      ${money(o.min_amount_paise)} to ${money(o.max_amount_paise)} can be converted.</p>
    <section class="card"><div class="list">
      ${(o.items || []).map((i) => `<div class="item" role="link" tabindex="0" data-emi-entry="${esc(i.entry_id)}">
        <div class="ico" aria-hidden="true">${esc((i.merchant || "PU").slice(0, 2).toUpperCase())}</div>
        <div class="body"><div class="name">${esc(i.merchant || i.narrative || "Purchase")}</div>
          <div class="meta">${shortDate(i.date)} · ${i.billed ? "Billed" : "Unbilled"}</div></div>
        <div class="amt">${money(i.amount_paise)}</div></div>`).join("")
        || `<div class="empty">No purchases can be converted right now.</div>`}
    </div></section>`}`;
}

async function renderEmiConvert(entryId) {
  state.route = "loans";
  setChrome(true);
  const accountId = state.account.account_id;
  const o = await api(`/accounts/${accountId}/emi-offers`);
  const item = (o.items || []).find((i) => i.entry_id === entryId);
  if (!o.eligible || !item) { toast(o.message || "This purchase can't be converted.", "error"); location.hash = "#/emi"; return; }
  $("#screen").innerHTML = `
    <a class="btn ghost back" href="#/emi">← Convert to EMI</a>
    <div class="card tight"><div class="card-top"><div><div class="name" style="font-weight:700">${esc(item.merchant || item.narrative || "Purchase")}</div>
      <div class="muted">${shortDate(item.date)}</div></div>
      <div class="figure" style="font-size:16px;margin:0">${money(item.amount_paise)}</div></div></div>
    <section class="card">
      <h2 class="section">Choose a tenure</h2>
      <div class="chips wrap" id="tenures" role="radiogroup" aria-label="Tenure" style="margin-top:10px">
        ${o.tenures.map((t) => `<button type="button" role="radio" aria-checked="false" data-tenure="${t.months}">${t.months} months</button>`).join("")}
      </div>
      <div id="quote" aria-live="polite"></div>
    </section>`;
  let quote = null;
  const box = $("#quote");
  document.querySelectorAll("[data-tenure]").forEach((b) => b.addEventListener("click", async () => {
    document.querySelectorAll("[data-tenure]").forEach((x) => x.setAttribute("aria-checked", String(x === b)));
    box.innerHTML = `<div class="empty" aria-busy="true">Working out your EMI…</div>`;
    try {
      quote = await api(`/accounts/${accountId}/emi/quote`, { method: "POST",
        body: { entry_id: entryId, tenure_months: Number(b.dataset.tenure) } });
    } catch (err) {
      quote = null; box.innerHTML = `<p class="note bad">${esc(err.message)}</p>`; return;
    }
    box.innerHTML = `
      <div class="figure" style="margin-top:14px">${money(quote.emi_paise)}<span class="muted" style="font-family:var(--sans);font-size:13px"> / month</span></div>
      <div class="row" style="margin-top:8px"><span class="k">Tenure</span><span class="v">${quote.tenure_months} months</span></div>
      <div class="row"><span class="k">Interest rate</span><span class="v">${(quote.roi_bp / 100).toFixed(2)}% a year</span></div>
      <div class="row"><span class="k">Total interest</span><span class="v">${money(quote.interest_paise)}</span></div>
      <div class="row"><span class="k">GST on interest</span><span class="v">${money(quote.gst_paise)}</span></div>
      <div class="row"><span class="k">You'll pay in all</span><span class="v">${money(quote.total_paise)}</span></div>
      ${quote.processing_fee_code ? `<p class="note">A processing fee may apply and will show on your next statement.</p>` : ""}
      <label class="consent"><input type="checkbox" id="emi-consent" />
        <span>I agree to convert this purchase into ${quote.tenure_months} monthly instalments of ${money(quote.emi_paise)} on these terms.</span></label>
      <button class="btn block" id="emi-go" style="margin-top:12px">Convert to EMI</button>
      <div class="hint" style="margin-top:6px">This offer holds until ${shortTime(quote.expires_at)}.</div>`;
    $("#emi-go").addEventListener("click", (e) => {
      if (!$("#emi-consent").checked) { toast("Tick the box to agree to the terms.", "error"); return; }
      once(e.currentTarget, async (key) => {
        const r = await api(`/accounts/${accountId}/emi`, { method: "POST", idem: key,
          body: { quote_id: quote.quote_id, accept_terms: true } });
        toast(`Done. ${money(r.emi_paise)} a month for ${r.tenure_months} months.`);
        location.hash = `#/loans/${r.loan_id}`;
      });
    });
  }));
}

/* ---------------- profile ---------------- */
async function renderProfile() {
  state.route = "home";
  setChrome(true);
  const p = await api("/profile");
  $("#screen").innerHTML = `
    <a class="btn ghost back" href="#/home">← Home</a>
    <h1 class="title">Profile</h1>
    <section class="card">
      <div class="row"><span class="k">Name</span><span class="v" style="font-family:var(--sans)">${esc(p.name)}</span></div>
      <div class="row"><span class="k">Customer ID</span><span class="v">${esc(p.cif || "—")}</span></div>
      <div class="row"><span class="k">Mobile</span><span class="v">${esc(p.mobile)}</span></div>
      <div class="row"><span class="k">E-mail</span><span class="v">${esc(p.email || "Not added")}</span></div>
      <p class="note">To change your mobile or e-mail, call support. We'll confirm it with a code.</p>
    </section>
    <section class="card">
      <div class="field">
        <label for="lang">Language for calls and messages</label>
        <select id="lang">${p.languages.map((l) => `<option value="${esc(l.code)}" ${l.code === p.language ? "selected" : ""}>${esc(l.label)}${l.native && l.native !== l.label ? ` · ${esc(l.native)}` : ""}</option>`).join("")}</select>
      </div>
    </section>
    <section class="card"><div class="list">
      <a class="item link-row" href="#/requests"><div class="body"><div class="name">Requests</div><div class="meta">Disputes and service requests</div></div><span class="chev" aria-hidden="true">›</span></a>
      ${state.account.product_type === "PERSONAL_LOAN" ? "" : `<a class="item link-row" href="#/card"><div class="body"><div class="name">Card settings</div><div class="meta">Freeze, limits on use, lost or stolen</div></div><span class="chev" aria-hidden="true">›</span></a>`}
    </div></section>
    <button class="btn secondary block" type="button" id="signout-2">Sign out</button>`;
  $("#lang").addEventListener("change", async (e) => {
    const select = e.target;
    const before = p.language;
    select.disabled = true;
    try {
      const r = await api("/profile/language", { method: "PUT", body: { language: select.value } });
      p.language = r.language;
      toast(`Language set to ${r.language_label}.`);
    } catch (err) { select.value = before; toast(err.message, "error"); }
    finally { select.disabled = false; }
  });
  $("#signout-2").addEventListener("click", () => signOut());
}

/* ---------------- support hub + WhatsApp-style live voice call ---------------- */
function renderSupport() {
  state.route = "support";
  setChrome(true);
  const inCall = liveCall.active;
  $("#screen").innerHTML = `
    <h1 class="title">Support</h1>
    <section class="support-hero">
      <div class="support-hero-ico" aria-hidden="true">
        <svg viewBox="0 0 24 24" width="26" height="26" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M22 16.92v3a2 2 0 0 1-2.18 2 19.79 19.79 0 0 1-8.63-3.07 19.5 19.5 0 0 1-6-6 19.79 19.79 0 0 1-3.07-8.67A2 2 0 0 1 4.11 2h3a2 2 0 0 1 2 1.72 12.84 12.84 0 0 0 .7 2.81 2 2 0 0 1-.45 2.11L8.09 9.91a16 16 0 0 0 6 6l1.27-1.27a2 2 0 0 1 2.11-.45 12.84 12.84 0 0 0 2.81.7A2 2 0 0 1 22 16.92z"/></svg>
      </div>
      <h2>${inCall ? "Call in progress" : "Talk to Unhold Support"}</h2>
      <p>${inCall ? "You're connected to a live voice specialist. Tap below to return to the call screen."
        : "Instant voice call with our AI banking specialist — speaks your language, sees your account, and resolves requests live."}</p>
      <button class="btn emerald block" id="start-voice-call" type="button">
        ${inCall ? "Return to active call" : "Start live voice call"}
      </button>
    </section>

    <section class="card tight">
      <div class="list">
        <div class="item" role="link" tabindex="0" id="start-vkyc-call">
          <div class="ico" style="background:rgba(16,185,129,.14);color:var(--emerald)" aria-hidden="true">
            <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2"><polygon points="23 7 16 12 23 17 23 7"/><rect x="1" y="5" width="15" height="14" rx="2" ry="2"/></svg>
          </div>
          <div class="body">
            <div class="name">Complete Live Video KYC (RBI V-CIP)</div>
            <div class="meta">Live liveness, OVD capture &amp; real-time face match</div>
          </div>
          <span class="chev" aria-hidden="true">›</span>
        </div>
        <div class="item" role="link" tabindex="0" id="start-chat-call">
          <div class="ico spend" aria-hidden="true">
            <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>
          </div>
          <div class="body">
            <div class="name">Chat with Support</div>
            <div class="meta">Prefer typing? Message our support assistant</div>
          </div>
          <span class="chev" aria-hidden="true">›</span>
        </div>
        <a class="item link-row" href="#/requests">
          <div class="ico amber" aria-hidden="true">
            <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2"><path d="M9 11l3 3L22 4"/><path d="M21 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11"/></svg>
          </div>
          <div class="body">
            <div class="name">Track requests &amp; disputes</div>
            <div class="meta">View open tickets, waivers, and resolutions</div>
          </div>
          <span class="chev" aria-hidden="true">›</span>
        </a>
      </div>
    </section>

    <section class="card">
      <h2 class="section" style="margin-bottom:6px">What we can help with</h2>
      <div class="list">
        ${[
          ["Balances, bills & due dates", "Check statement dues, minimum due, or unbilled spends"],
          ["Fee & charge waivers", "Request late fee, annual fee, or interest waivers"],
          ["Card controls & replacement", "Freeze, replace, or update international/UPI settings"],
          ["EMIs, loans & foreclosure", "Convert purchases or check loan foreclosure quotes"],
          ["Disputes & fraud reporting", "Flag unrecognised transactions or billing errors"],
        ].map(([t, sub]) => `<div class="item static"><div class="body">
          <div class="name">${esc(t)}</div><div class="meta">${esc(sub)}</div>
        </div></div>`).join("")}
      </div>
    </section>`;
  $("#start-voice-call").addEventListener("click", () => {
    if (liveCall.active) liveCall.expand();
    else liveCall.start();
  });
  $("#start-vkyc-call")?.addEventListener("click", () => liveVkyc.open());
  $("#start-chat-call").addEventListener("click", startCall);
}

/* ---------------- WhatsApp-style Live Voice Call Engine ---------------- */
const liveCall = {
  active: false,
  minimized: false,
  muted: false,
  speaker: true,
  drawerOpen: false,
  ws: null,
  sessionId: null,
  micStream: null,
  recCtx: null,
  processor: null,
  sourceNode: null,
  playCtx: null,
  gainNode: null,
  nextPlayTime: 0,
  activeSources: [],
  startedAt: 0,
  timerId: null,
  pingId: null,
  speakTimer: null,
  inDraft: "",
  outDraft: "",

  _fmtTimer(sec) {
    const m = String(Math.floor(sec / 60)).padStart(2, "0");
    const s = String(sec % 60).padStart(2, "0");
    return `${m}:${s}`;
  },

  _pcmToB64(float32, inputRate) {
    const ratio = inputRate / 16000;
    const outLen = Math.max(1, Math.floor(float32.length / ratio));
    const buf = new ArrayBuffer(outLen * 2);
    const view = new DataView(buf);
    for (let i = 0; i < outLen; i++) {
      const idx = Math.min(float32.length - 1, Math.floor(i * ratio));
      const s = Math.max(-1, Math.min(1, float32[idx]));
      view.setInt16(i * 2, s < 0 ? s * 0x8000 : s * 0x7fff, true);
    }
    const bytes = new Uint8Array(buf);
    let bin = "";
    for (let i = 0; i < bytes.length; i++) bin += String.fromCharCode(bytes[i]);
    return btoa(bin);
  },

  _flushPlayback() {
    this.activeSources.forEach((src) => { try { src.stop(); } catch (_) {} });
    this.activeSources = [];
    if (this.playCtx) this.nextPlayTime = this.playCtx.currentTime;
    this._setSpeaking(false);
  },

  _playPcm24k(b64) {
    if (!this.playCtx) {
      const AC = window.AudioContext || window.webkitAudioContext;
      this.playCtx = new AC({ sampleRate: 24000 });
      this.gainNode = this.playCtx.createGain();
      this.gainNode.gain.value = this.speaker ? 1.0 : 0.35;
      this.gainNode.connect(this.playCtx.destination);
      this.nextPlayTime = this.playCtx.currentTime;
    }
    if (this.playCtx.state === "suspended") this.playCtx.resume().catch(() => {});
    const bin = atob(b64);
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    const view = new DataView(bytes.buffer);
    const samples = Math.floor(bin.length / 2);
    if (!samples) return;
    const ab = this.playCtx.createBuffer(1, samples, 24000);
    const ch = ab.getChannelData(0);
    for (let i = 0; i < samples; i++) ch[i] = view.getInt16(i * 2, true) / 32768;
    const src = this.playCtx.createBufferSource();
    src.buffer = ab;
    src.connect(this.gainNode);
    const now = this.playCtx.currentTime;
    if (this.nextPlayTime < now) this.nextPlayTime = now + 0.02;
    src.start(this.nextPlayTime);
    this.nextPlayTime += ab.duration;
    this.activeSources.push(src);
    this._setSpeaking(true);
    src.onended = () => {
      this.activeSources = this.activeSources.filter((x) => x !== src);
      if (!this.activeSources.length) this._setSpeaking(false);
    };
  },

  _setSpeaking(on) {
    const halo = $("#call-halo");
    const wave = $("#call-wave");
    if (halo) halo.classList.toggle("is-speaking", on);
    if (wave) wave.classList.toggle("active", on);
    if (on) {
      this._setState("Speaking…");
      clearTimeout(this.speakTimer);
      this.speakTimer = setTimeout(() => {
        if (this.active && !this.activeSources.length) {
          this._setState(this.muted ? "Muted" : "Connected · Listening");
        }
      }, 900);
    }
  },

  _setState(txt) {
    const el = $("#call-state");
    if (el) el.textContent = txt;
  },

  _addCaption(role, text) {
    if (!text || !text.trim()) return;
    const preview = $("#call-caption-preview");
    if (preview && role !== "system") preview.textContent = text.trim();
    const feed = $("#call-drawer-feed");
    if (!feed) return;
    const empty = feed.querySelector(".call-drawer-empty");
    if (empty) empty.remove();
    const div = document.createElement("div");
    div.className = `call-line ${role}`;
    div.textContent = text.trim();
    feed.appendChild(div);
    feed.scrollTop = feed.scrollHeight;
  },

  _syncUI() {
    const showOverlay = this.active && !this.minimized;
    $("#call-overlay").hidden = !showOverlay;
    $("#call-pill").hidden = !this.active || !this.minimized;
    document.body.classList.toggle("in-call", showOverlay);
    const tabDot = $("#tab-call-dot");
    if (tabDot) tabDot.hidden = !this.active;
    const muteBtn = $("#call-btn-mute");
    if (muteBtn) {
      muteBtn.classList.toggle("is-muted", this.muted);
      muteBtn.setAttribute("aria-pressed", String(this.muted));
    }
    const muteLbl = $("#call-mute-lbl");
    if (muteLbl) muteLbl.textContent = this.muted ? "Unmute" : "Mute";
    const pillMute = $("#call-pill-mute");
    if (pillMute) pillMute.classList.toggle("is-muted", this.muted);
    const spkBtn = $("#call-btn-speaker");
    if (spkBtn) {
      spkBtn.classList.toggle("is-on", this.speaker);
      spkBtn.setAttribute("aria-pressed", String(this.speaker));
    }
    const spkLbl = $("#call-spk-lbl");
    if (spkLbl) spkLbl.textContent = this.speaker ? "Speaker" : "Earpiece";
    const capBtn = $("#call-btn-captions");
    if (capBtn) {
      capBtn.classList.toggle("is-on", this.drawerOpen);
      capBtn.setAttribute("aria-pressed", String(this.drawerOpen));
    }
    $("#call-drawer").hidden = !this.drawerOpen;
    $("#call-stage").hidden = this.drawerOpen;
  },

  async _startMic() {
    if (!navigator.mediaDevices?.getUserMedia) {
      this._addCaption("system", "Microphone unavailable — use Captions to type messages.");
      this.drawerOpen = true;
      this._syncUI();
      return;
    }
    try {
      this.micStream = await navigator.mediaDevices.getUserMedia({
        audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
      });
      const AC = window.AudioContext || window.webkitAudioContext;
      this.recCtx = new AC();
      this.sourceNode = this.recCtx.createMediaStreamSource(this.micStream);
      this.processor = this.recCtx.createScriptProcessor(4096, 1, 1);
      this.processor.onaudioprocess = (ev) => {
        if (!this.active || this.muted || !this.ws || this.ws.readyState !== WebSocket.OPEN) return;
        const b64 = this._pcmToB64(ev.inputBuffer.getChannelData(0), this.recCtx.sampleRate);
        this.ws.send(JSON.stringify({ type: "audio", data: b64 }));
      };
      this.sourceNode.connect(this.processor);
      this.processor.connect(this.recCtx.destination);
    } catch (err) {
      this._addCaption("system", "Mic blocked — tap Captions to chat during the call.");
      this.drawerOpen = true;
      this._syncUI();
    }
  },

  _stopMic() {
    if (this.processor) { try { this.processor.disconnect(); } catch (_) {} this.processor = null; }
    if (this.sourceNode) { try { this.sourceNode.disconnect(); } catch (_) {} this.sourceNode = null; }
    if (this.recCtx) { try { this.recCtx.close(); } catch (_) {} this.recCtx = null; }
    if (this.micStream) { this.micStream.getTracks().forEach((t) => t.stop()); this.micStream = null; }
    this._flushPlayback();
  },

  /* opts: { appCallId, wsPath, peer } for Voice Footprint Ring app calls,
     or { mode, taskId, accountId, peerName } for Offers/Collections WhatsApp-style outbound calls. */
  async start(opts = {}) {
    if (this.active) { this.expand(); return; }
    if (!state.token || (!state.account && !opts.wsPath && !opts.accountId)) { toast("Sign in first to call support.", "error"); return; }
    this.appCallId = opts.appCallId || null;
    this.remoteEnded = false;

    const callMode = (opts.mode || "INBOUND").toUpperCase();
    const callTaskId = opts.taskId || null;
    const callAccountId = opts.accountId || state.account?.account_id || "";
    const peerName = opts.peerName || opts.peer || "Unhold Support";

    this.active = true;
    this.minimized = false;
    this.muted = false;
    this.speaker = true;
    this.drawerOpen = false;
    this.inDraft = "";
    this.outDraft = "";
    this.startedAt = Date.now();

    const peerEl = $("#call-peer"); if (peerEl) peerEl.textContent = peerName;
    const pillTitle = $("#call-pill-title"); if (pillTitle) pillTitle.textContent = peerName;
    const avEl = $("#call-avatar"); if (avEl) avEl.textContent = peerName.trim().charAt(0).toUpperCase();

    // Pre-warm playback AudioContext inside click gesture
    try {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (!this.playCtx) {
        this.playCtx = new AC({ sampleRate: 24000 });
        this.gainNode = this.playCtx.createGain();
        this.gainNode.gain.value = 1.0;
        this.gainNode.connect(this.playCtx.destination);
      }
      if (this.playCtx.state === "suspended") this.playCtx.resume().catch(() => {});
      this.nextPlayTime = this.playCtx.currentTime;
    } catch (_) {}

    const feed = $("#call-drawer-feed");
    if (feed) feed.innerHTML = `<div class="call-drawer-empty">Speak naturally — live captions and actions appear here.</div>`;
    const preview = $("#call-caption-preview");
    if (preview) preview.textContent = "";
    $("#call-timer").textContent = "00:00";
    $("#call-pill-timer").textContent = "00:00";
    this._setState("Connecting…");
    this._syncUI();

    clearInterval(this.timerId);
    this.timerId = setInterval(() => {
      const sec = Math.floor((Date.now() - this.startedAt) / 1000);
      const t = this._fmtTimer(sec);
      const el1 = $("#call-timer"); if (el1) el1.textContent = t;
      const el2 = $("#call-pill-timer"); if (el2) el2.textContent = t;
    }, 1000);

    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    let wsUrl = opts.wsPath
      ? `${proto}//${location.host}${opts.wsPath}?token=${encodeURIComponent(state.token)}`
      : `${proto}//${location.host}/api/app/v1/support/live?token=${encodeURIComponent(state.token)}&account_id=${encodeURIComponent(callAccountId)}&mode=${encodeURIComponent(callMode)}`;
    if (!opts.wsPath && callTaskId) wsUrl += `&task_id=${encodeURIComponent(callTaskId)}`;
    const ws = new WebSocket(wsUrl);
    this.ws = ws;

    ws.onopen = async () => {
      this._setState("Connected · Listening");
      if (this.appCallId) this._watchBankSide();
      clearInterval(this.pingId);
      this.pingId = setInterval(() => {
        if (this.ws && this.ws.readyState === WebSocket.OPEN) {
          try { this.ws.send(JSON.stringify({ type: "ping" })); } catch (_) {}
        }
      }, 15000);
      await this._startMic();
    };

    ws.onmessage = (ev) => {
      let msg;
      try { msg = JSON.parse(ev.data); } catch (_) { return; }
      if (msg.type === "pong") return;
      if (msg.type === "session") {
        this.sessionId = msg.session_id;
        this._setState(msg.engine === "gemini_live" ? "Connected · Listening" : "Connected · Text Mode");
      } else if (msg.type === "reconnecting") {
        this._setState(`Reconnecting (${msg.attempt || 1})…`);
      } else if (msg.type === "reconnected") {
        this._setState(this.muted ? "Muted" : "Connected · Listening");
      } else if (msg.type === "audio" && msg.data) {
        this._playPcm24k(msg.data);
      } else if (msg.type === "interrupted") {
        this._flushPlayback();
        this._setState(this.muted ? "Muted" : "Connected · Listening");
      } else if (msg.type === "input_transcript" && msg.text) {
        this.inDraft += msg.text;
        if (msg.finished) { this._addCaption("customer", this.inDraft); this.inDraft = ""; }
      } else if (msg.type === "output_transcript") {
        if (msg.text) this.outDraft += msg.text;
        if (msg.finished && this.outDraft.trim()) { this._addCaption("agent", this.outDraft); this.outDraft = ""; }
      } else if (msg.type === "text" && msg.text) {
        this._addCaption("agent", msg.text);
      } else if (msg.type === "tool") {
        const sr = msg.sr_alias || msg.service_request_id;
        this._addCaption("system", sr ? `Action completed · ${sr}` : `Checked ${human(msg.name)}`);
        refreshAccounts().catch(() => {});
      } else if (msg.type === "turn_complete") {
        if (this.inDraft.trim()) { this._addCaption("customer", this.inDraft); this.inDraft = ""; }
        if (this.outDraft.trim()) { this._addCaption("agent", this.outDraft); this.outDraft = ""; }
      } else if (msg.type === "agent_hangup") {
        this._setState("Call ended");
        const waitMs = this.playCtx ? Math.max(400, Math.min(4000, Math.round((this.nextPlayTime - this.playCtx.currentTime) * 1000) + 250)) : 500;
        setTimeout(() => { if (this.active) this.end(false); }, waitMs);
      } else if (msg.type === "error") {
        toast(msg.message || "Call could not connect.", "error");
        this.end(true);
      }
    };

    ws.onerror = () => {
      if (this.active) toast("Connection interrupted. Please try again.", "error");
    };

    ws.onclose = () => {
      if (this.active) this.end(true);
    };
  },

  minimize() {
    if (!this.active) return;
    this.minimized = true;
    this._syncUI();
  },

  expand() {
    if (!this.active) return;
    this.minimized = false;
    this._syncUI();
  },

  toggleMute() {
    if (!this.active) return;
    this.muted = !this.muted;
    this._setState(this.muted ? "Muted" : "Connected · Listening");
    this._syncUI();
  },

  toggleSpeaker() {
    if (!this.active) return;
    this.speaker = !this.speaker;
    if (this.gainNode) this.gainNode.gain.value = this.speaker ? 1.0 : 0.35;
    this._syncUI();
  },

  toggleDrawer() {
    this.drawerOpen = !this.drawerOpen;
    this._syncUI();
  },

  sendText() {
    const inp = $("#call-text-input");
    if (!inp || !this.ws || this.ws.readyState !== WebSocket.OPEN) return;
    const text = inp.value.trim();
    if (!text) return;
    inp.value = "";
    this._addCaption("customer", text);
    this.ws.send(JSON.stringify({ type: "text", text }));
  },

  /* A call from the bank can also be ended on the bank's side (the operator): notice it and hang up. */
  _watchBankSide() {
    clearInterval(this.watchId);
    const id = this.appCallId;
    this.watchId = setInterval(async () => {
      if (!this.active || this.appCallId !== id) { clearInterval(this.watchId); return; }
      const c = await api(`/calls/${encodeURIComponent(id)}`).catch(() => null);
      if (c && c.status !== "ANSWERED" && this.active && this.appCallId === id) {
        this.remoteEnded = true;
        toast("The bank ended the call.");
        this.end(true);
      }
    }, 3000);
  },

  end(silent = false) {
    const wasActive = this.active;
    const appCallId = this.appCallId;
    const ws0 = this.ws;
    this.active = false;
    this.minimized = false;
    clearInterval(this.watchId); this.watchId = null;
    clearInterval(this.timerId); this.timerId = null;
    clearInterval(this.pingId); this.pingId = null;
    clearTimeout(this.speakTimer);
    if (this.ws) {
      const ws = this.ws; this.ws = null;
      if (ws.readyState === WebSocket.OPEN) {
        try { ws.send(JSON.stringify({ type: "close" })); } catch (_) {}
      }
      try { ws.close(); } catch (_) {}
    }
    this._stopMic();
    this._syncUI();
    if (wasActive && !silent) toast("Call ended.");
    if (appCallId) {
      // Tell the bank once the conversation has closed, so its last words are on the record.
      this.appCallId = null;
      if (!this.remoteEnded) {
        const hangUp = () => api(`/calls/${encodeURIComponent(appCallId)}/hangup`, { method: "POST" }).catch(() => {});
        if (ws0 && ws0.readyState !== WebSocket.CLOSED) ws0.addEventListener("close", () => setTimeout(hangUp, 400), { once: true });
        setTimeout(hangUp, 2500);       // the server ignores a second hang-up
      }
      for (const id of ["#call-peer", "#call-pill-title"]) { const el = $(id); if (el) el.textContent = "Unhold Support"; }
      const av = $("#call-avatar"); if (av) av.textContent = "U";
      return;
    }
    if (state.route === "support") renderSupport();
  },
};

// Wire persistent WhatsApp-style call controls once
$("#call-minimize")?.addEventListener("click", () => liveCall.minimize());
$("#call-pill-expand")?.addEventListener("click", () => liveCall.expand());
$("#call-btn-mute")?.addEventListener("click", () => liveCall.toggleMute());
$("#call-pill-mute")?.addEventListener("click", () => liveCall.toggleMute());
$("#call-btn-speaker")?.addEventListener("click", () => liveCall.toggleSpeaker());
$("#call-btn-captions")?.addEventListener("click", () => liveCall.toggleDrawer());
$("#call-toggle-drawer")?.addEventListener("click", () => liveCall.toggleDrawer());
$("#call-drawer-close")?.addEventListener("click", () => liveCall.toggleDrawer());
$("#call-btn-end")?.addEventListener("click", () => liveCall.end(false));
$("#call-pill-end")?.addEventListener("click", () => liveCall.end(false));
$("#call-text-send")?.addEventListener("click", () => liveCall.sendText());
$("#call-text-input")?.addEventListener("keydown", (e) => { if (e.key === "Enter") liveCall.sendText(); });

/* ---------------- WhatsApp-style Incoming Outbound Call Poller (Offers & Collections) ---------------- */
const incomingCall = {
  ring: null,
  pollId: null,
  chimeId: null,
  audioCtx: null,

  _playChime() {
    try {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (!this.audioCtx) this.audioCtx = new AC();
      if (this.audioCtx.state === "suspended") this.audioCtx.resume().catch(() => {});
      const now = this.audioCtx.currentTime;
      [[523.25, 0, 0.22], [659.25, 0.24, 0.26]].forEach(([freq, offset, dur]) => {
        const osc = this.audioCtx.createOscillator();
        const gain = this.audioCtx.createGain();
        osc.type = "sine";
        osc.frequency.value = freq;
        gain.gain.setValueAtTime(0.001, now + offset);
        gain.gain.exponentialRampToValueAtTime(0.12, now + offset + 0.04);
        gain.gain.exponentialRampToValueAtTime(0.001, now + offset + dur);
        osc.connect(gain);
        gain.connect(this.audioCtx.destination);
        osc.start(now + offset);
        osc.stop(now + offset + dur + 0.02);
      });
    } catch (_) {}
  },

  show(ring) {
    if (this.ring?.ring_id === ring.ring_id) return;
    this.ring = ring;
    $("#inc-tag").textContent = ring.caller_label || "Sunrise Bank";
    $("#inc-title").textContent = ring.campaign_title || "Incoming Call";
    $("#inc-subtitle").textContent = ring.subtitle || "Tap Accept to speak with our specialist";
    $("#inc-avatar").textContent = (ring.caller_label || "S").trim().charAt(0).toUpperCase();
    $("#incoming-overlay").hidden = false;
    document.body.classList.add("in-call");
    this._playChime();
    clearInterval(this.chimeId);
    this.chimeId = setInterval(() => { if (this.ring) this._playChime(); }, 2600);
  },

  hide() {
    this.ring = null;
    clearInterval(this.chimeId);
    this.chimeId = null;
    $("#incoming-overlay").hidden = true;
    if (!liveCall.active || liveCall.minimized) document.body.classList.remove("in-call");
  },

  async accept() {
    const r = this.ring;
    if (!r) return;
    this.hide();
    api(`/support/incoming/${encodeURIComponent(r.ring_id)}/respond`, {
      method: "POST", body: { action: "ACCEPT" },
    }).catch(() => {});
    liveCall.start({
      mode: r.mode || "OUTBOUND_COLLECTIONS_OTS",
      taskId: r.task_id || null,
      accountId: r.account_id || state.account?.account_id,
      peerName: r.caller_label || "Sunrise Bank",
    });
  },

  async decline() {
    const r = this.ring;
    if (!r) return;
    this.hide();
    api(`/support/incoming/${encodeURIComponent(r.ring_id)}/respond`, {
      method: "POST", body: { action: "DECLINE" },
    }).catch(() => {});
    toast("Call declined.");
  },

  startPolling() {
    if (this.pollId) return;
    this.pollId = setInterval(async () => {
      if (!state.token || liveCall.active) return;
      try {
        const res = await api("/support/incoming");
        if (res && res.ring && res.ring.status === "RINGING") {
          this.show(res.ring);
        } else if (this.ring && (!res || !res.ring || res.ring.ring_id !== this.ring.ring_id)) {
          this.hide();
        }
      } catch (_) {}
    }, 2200);
  },

  stopPolling() {
    clearInterval(this.pollId);
    this.pollId = null;
    this.hide();
  },
};

$("#inc-accept")?.addEventListener("click", () => incomingCall.accept());
$("#inc-decline")?.addEventListener("click", () => incomingCall.decline());
incomingCall.startPolling();

/* ---------------- Incoming calls from the bank (Voice Footprint Ring app) ---------------- */
const incoming = {
  pollId: null, countId: null, call: null, busy: false, tone: null, toneId: null,

  start() {
    clearInterval(this.pollId);
    this.pollId = setInterval(() => this.check(), 3000);
    this.check();
  },

  stop() {
    clearInterval(this.pollId); this.pollId = null;
    this.hide();
  },

  async check() {
    if (!state.token || this.busy) return;
    const d = await api("/calls/incoming").catch(() => null);
    if (!d || !state.token || this.busy) return;
    const c = d.call;
    if (!c) {
      if (this.call && this.call.status === "RINGING") toast("Missed call from Unhold Bank.");
      this.hide();
      return;
    }
    if (liveCall.active && liveCall.appCallId === c.app_call_id) return;
    if (c.status === "RINGING" && liveCall.active) return;
    this.show(c);
  },

  show(c) {
    const fresh = !this.call || this.call.app_call_id !== c.app_call_id || this.call.status !== c.status;
    this.call = c;
    const ringing = c.status === "RINGING";
    $("#incoming-caller").textContent = c.caller || "Unhold Bank";
    $("#incoming-purpose").textContent = ringing ? (c.purpose || "") : "You are on this call. Return to it, or hang up.";
    $("#incoming-kind").textContent = ringing ? "Incoming voice call" : "Call in progress";
    $("#incoming-pickup-lbl").textContent = ringing ? "Pick up" : "Return to call";
    $("#incoming-decline-lbl").textContent = ringing ? "Decline" : "Hang up";
    $("#incoming-pickup").disabled = $("#incoming-decline").disabled = false;
    const el = $("#incoming-call");
    const wasHidden = el.hidden;
    el.hidden = false;
    if (wasHidden || fresh) $("#incoming-pickup").focus();
    clearInterval(this.countId);
    if (ringing) {
      let left = c.ring_seconds_left ?? 45;
      const tick = () => { $("#incoming-count").textContent = left > 0 ? `Ringing · ${left}s` : "Ringing"; left -= 1; };
      tick();
      this.countId = setInterval(tick, 1000);
      this.ring(true);
    } else {
      $("#incoming-count").textContent = "";
      this.ring(false);
    }
  },

  hide() {
    clearInterval(this.countId); this.countId = null;
    this.ring(false);
    this.call = null;
    const el = $("#incoming-call");
    if (el) el.hidden = true;
  },

  ring(on) {
    clearInterval(this.toneId); this.toneId = null;
    if (navigator.vibrate) navigator.vibrate(on ? [400, 200, 400] : 0);
    if (!on) return;
    const beep = () => {
      try {
        const AC = window.AudioContext || window.webkitAudioContext;
        this.tone = this.tone || new AC();
        if (this.tone.state === "suspended") this.tone.resume().catch(() => {});
        const t0 = this.tone.currentTime;
        [0, 0.35].forEach((dt) => {
          const o = this.tone.createOscillator(), g = this.tone.createGain();
          o.frequency.value = 440; o.connect(g); g.connect(this.tone.destination);
          g.gain.setValueAtTime(0.0001, t0 + dt);
          g.gain.exponentialRampToValueAtTime(0.12, t0 + dt + 0.03);
          g.gain.exponentialRampToValueAtTime(0.0001, t0 + dt + 0.28);
          o.start(t0 + dt); o.stop(t0 + dt + 0.3);
        });
      } catch (_) {}
    };
    beep();
    this.toneId = setInterval(beep, 2400);
  },

  async pickUp() {
    const c = this.call;
    if (!c || this.busy) return;
    this.busy = true;
    $("#incoming-pickup").disabled = $("#incoming-decline").disabled = true;
    try {
      if (c.status === "RINGING") await api(`/calls/${encodeURIComponent(c.app_call_id)}/answer`, { method: "POST" });
      this.hide();
      await liveCall.start({ appCallId: c.app_call_id, peer: c.caller || "Unhold Bank",
                             wsPath: `/api/app/v1/calls/${encodeURIComponent(c.app_call_id)}/live` });
    } catch (err) {
      toast(err.message || "The call could not be picked up.", "error");
      this.hide();
    } finally { this.busy = false; }
  },

  async decline() {
    const c = this.call;
    if (!c || this.busy) return;
    this.busy = true;
    $("#incoming-pickup").disabled = $("#incoming-decline").disabled = true;
    try {
      const path = c.status === "RINGING" ? "decline" : "hangup";
      await api(`/calls/${encodeURIComponent(c.app_call_id)}/${path}`, { method: "POST" });
      toast(path === "decline" ? "Call declined." : "Call ended.");
    } catch (err) { toast(err.message || "Could not end the call.", "error"); }
    this.hide();
    this.busy = false;
  },
};

$("#incoming-pickup")?.addEventListener("click", () => incoming.pickUp());
$("#incoming-decline")?.addEventListener("click", () => incoming.decline());

async function startCall() {
  try {
    const data = await api("/support/calls", { method: "POST",
      body: { account_id: state.account.account_id, reason: "SUPPORT" } });
    state.call = { id: data.call_id, agent: data.agent,
                   turns: [{ speaker: "AGENT", text: data.greeting }] };
    // Kept so a reload resumes the call instead of leaving it open on the bank's side.
    sessionStorage.setItem("unhold.consumer.call", data.call_id);
    location.hash = "#/call";
  } catch (err) { toast(err.message, "error"); }
}

async function renderCall() {
  state.route = "support";
  setChrome(true);
  if (!state.call) {
    const saved = sessionStorage.getItem("unhold.consumer.call");
    if (saved) {
      const call = await api(`/support/calls/${encodeURIComponent(saved)}`).catch(() => null);
      if (call && call.status === "ACTIVE") {
        state.call = { id: call.call_id, agent: call.agent, turns: call.turns };
      } else {
        sessionStorage.removeItem("unhold.consumer.call");
      }
    }
  }
  const c = state.call;
  if (!c) { location.hash = "#/support"; return; }
  $("#screen").innerHTML = `
    <div class="call-head">
      <div class="avatar">${esc((c.agent.name || "A").charAt(0))}</div>
      <div style="flex:1;min-width:0">
        <div style="font-weight:700">${esc(c.agent.name)} · Unhold support</div>
        <div class="call-status"><span class="dot"></span> Connected · agent can see your account</div>
      </div>
      <button class="icon-btn" id="end-call">End</button>
    </div>
    <div class="chips" id="chips">
      ${["What is my outstanding?", "When is my payment due?", "Show my last transactions",
         "I want to block my card"].map((s) => `<button data-say="${esc(s)}">${esc(s)}</button>`).join("")}
    </div>
    <div class="transcript" id="transcript" aria-live="polite"></div>
    <div class="typing" id="typing" role="status" hidden>${esc(c.agent.name)} is replying…</div>
    <div class="composer">
      <label class="sr-only" for="say">Message</label>
      <input id="say" placeholder="Type what you'd say on the call…" autocomplete="off" maxlength="1000" />
      <button class="btn" id="send">Send</button>
    </div>`;
  const send = async (text) => {
    const message = (text ?? $("#say").value).trim();
    if (!message || state.callBusy) return;
    state.callBusy = true;
    $("#say").value = "";
    c.turns.push({ speaker: "CUSTOMER", text: message });
    paintTranscript();
    $("#typing").hidden = false;
    try {
      const data = await api(`/support/calls/${c.id}/messages`, { method: "POST",
        body: { message } });
      c.turns.push({ speaker: "AGENT", text: data.reply });
    } catch (err) {
      if (err.code === "CONSUMER_UNAUTHORISED") return signOut("Your session ended. Sign in again to continue.");
      if (err.code === "CALL_ENDED") {
        sessionStorage.removeItem("unhold.consumer.call");
        state.call = null; toast("This call has ended.", "error"); location.hash = "#/support"; return;
      }
      c.turns.push({ speaker: "SYSTEM", text: err.message });
    } finally {
      state.callBusy = false;
      $("#typing").hidden = true;
      paintTranscript();
    }
  };
  function paintTranscript() {
    const box = $("#transcript"); if (!box) return;
    box.innerHTML = c.turns.map((t) => `<div class="bubble ${t.speaker.toLowerCase()}">
      ${t.speaker === "AGENT" ? `<div class="speaker">${esc(c.agent.name)}</div>` : ""}
      ${esc(t.text)}</div>`).join("");
    box.scrollIntoView({ block: "end", behavior: "smooth" });
  }
  paintTranscript();
  $("#end-call").addEventListener("click", endCall);
  $("#send").addEventListener("click", () => send());
  $("#say").addEventListener("keydown", (e) => { if (e.key === "Enter") send(); });
  document.querySelectorAll("[data-say]").forEach((b) =>
    b.addEventListener("click", () => { $("#say").value = b.dataset.say; send(b.dataset.say); }));
}

async function endCall() {
  try {
    const data = await api(`/support/calls/${state.call.id}/end`, { method: "POST", body: {} });
    state.call = null;
    sessionStorage.removeItem("unhold.consumer.call");
    toast(`Call ended · ${data.turns?.length || 0} messages recorded`, "info");
    location.hash = "#/support";
  } catch (err) { toast(err.message, "error"); }
}

async function downloadStatement(button) {
  await once(button, async () => {
    const blob = await api(`/accounts/${state.account.account_id}/bills/${encodeURIComponent(button.dataset.pdf)}/statement.pdf`);
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url; a.download = `unhold-statement-${button.dataset.pdfName}.pdf`;
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 10000);
  });
}

/* ---------------- router ---------------- */
async function route() {
  const hash = location.hash || "#/login";
  const [, view, param] = hash.split("/");
  try {
    if (!state.token) {
      const saved = sessionStorage.getItem("unhold.consumer.token");
      if (saved) {
        state.token = saved;
        const me = await api("/me");
        state.customer = me.customer; state.accounts = me.accounts || [];
        const picked = sessionStorage.getItem("unhold.consumer.account");
        state.account = state.accounts.find((a) => a.account_id === picked) || state.accounts[0] || null;
      }
    }
    if (!state.token) return renderLogin();
    if (!incoming.pollId) incoming.start();      // calls from the bank ring on any screen
    if (!state.account) {
      setChrome(true);
      $("#screen").innerHTML = `<div class="empty">No account is open for you yet. Once one is, it will show here.</div>`;
      return;
    }
    if (!["support", "call"].includes(view)) $("#screen").innerHTML = `<div class="empty" aria-busy="true">Loading…</div>`;
    switch (view) {
      case "home": return await renderHome();
      case "activity": return param ? await renderTxn(param) : await renderActivity();
      case "bills": return param ? await renderBill(param) : await renderBills();
      case "loans": return param ? await renderLoan(param) : await renderLoans();
      case "rewards": return await renderRewards();
      case "pay": return await renderPay();
      case "card": return await renderCard();
      case "card-report": return await renderCardReport(param);
      case "card-pin": return await renderCardPin(param);
      case "dispute": return await renderDispute(param);
      case "requests": return await renderRequests();
      case "emi": return param ? await renderEmiConvert(param) : await renderEmiOffers();
      case "profile": return await renderProfile();
      case "support": return renderSupport();
      case "call": return await renderCall();
      default: location.hash = "#/home";
    }
  } catch (err) {
    if (err.code === "CONSUMER_UNAUTHORISED") return signOut("Your session ended. Sign in again.");
    $("#screen").innerHTML = `<div class="empty" role="alert">${esc(err.message)}
      <div style="margin-top:12px"><button class="btn secondary" type="button" data-retry>Try again</button></div></div>`;
  }
}

document.addEventListener("click", (e) => {
  if (e.target.closest("[data-launch-voice]")) { liveCall.start(); return; }
  const txn = e.target.closest("[data-txn]");
  if (txn) { location.hash = `#/activity/${txn.dataset.txn}`; return; }
  const bill = e.target.closest("[data-bill]");
  if (bill) { location.hash = `#/bills/${bill.dataset.bill}`; return; }
  const loan = e.target.closest("[data-loan]");
  if (loan) { location.hash = `#/loans/${loan.dataset.loan}`; return; }
  const emi = e.target.closest("[data-emi-index]");
  if (emi) { renderEmi(emi.dataset.emiIndex); return; }
  const emiEntry = e.target.closest("[data-emi-entry]");
  if (emiEntry) { location.hash = `#/emi/${emiEntry.dataset.emiEntry}`; return; }
  const pdf = e.target.closest("[data-pdf]");
  if (pdf) { downloadStatement(pdf); return; }
  if (e.target.closest("[data-retry]")) { route(); return; }
});
// Rows behave like links for keyboard users too.
document.addEventListener("keydown", (e) => {
  if ((e.key === "Enter" || e.key === " ") && e.target.matches?.(".item[role=link]")) {
    e.preventDefault(); e.target.click();
  }
});
document.addEventListener("change", (e) => {
  if (e.target.matches("[data-freeze]")) { toggleFreeze(e.target); return; }
  if (e.target.matches("[data-control]")) { toggleControl(e.target); return; }
  if (e.target.id !== "account-pick") return;
  state.account = state.accounts.find((a) => a.account_id === e.target.value) || state.account;
  sessionStorage.setItem("unhold.consumer.account", state.account.account_id);
  if (location.hash === "#/home") route(); else location.hash = "#/home";
});

function signOut(message) {
  if (liveCall.active) liveCall.end(true);
  incoming.stop();
  sessionStorage.removeItem("unhold.consumer.token");
  sessionStorage.removeItem("unhold.consumer.call");
  state.token = null; state.call = null;
  if (location.hash !== "#/login") history.replaceState(null, "", "#/login");
  renderLogin();
  if (message) toast(message, "error");
}

window.addEventListener("hashchange", route);
route();
