/* Transaction detail: what the posting means for the customer, where it came
   from, how it was booked, and what an agent can do next. Kept in its own file
   so it layers over renderAccountPanel without touching the shared renderers. */

// Server source kinds → this console's drill screens.
const TXN_DRILL_KIND = { settlement: "stl-detail", bill: "bill", loan: "loan" };

function txnCopy(label, value) {
  if (!value) return `<span class="muted">—</span>`;
  return `<span class="txn-ref"><span class="mono">${esc(String(value))}</span>
    <button type="button" class="txn-copy" data-txn-copy="${esc(String(value))}" aria-label="Copy ${esc(label)}" title="Copy">⧉</button></span>`;
}

function txnTitle(e) {
  return e.merchant_name || e.narrative || e.numeric_code_label || humanize(e.transaction_code);
}

function txnKind(e, stl) {
  const sub = typeof txSubType === "function" ? txSubType(e, stl) : "";
  const label = e.numeric_code_label || humanize(e.transaction_type);
  return sub && sub !== "—" && sub.toLowerCase() !== String(label).toLowerCase() ? `${label} · ${sub}` : label;
}

function txnEffect(e) {
  const amt = money(Math.abs(e.billing_amount_paise ?? e.transaction_amount_paise));
  if (!e.customer_side) return "Bank-side line of the voucher. It doesn't change what the customer owes.";
  return e.direction === "D" ? `Adds ${amt} to what the customer owes.` : `Reduces what the customer owes by ${amt}.`;
}

function txnBillingLine(e, bill) {
  if (e.direction === "C") {
    return e.is_billed && bill ? `Shown on bill #${bill.number ?? bill.bill_number} (statement ${shortDate(bill.statement_date)}).` : "";
  }
  if (e.is_billed && bill) {
    return `Billed on statement #${bill.number ?? bill.bill_number} dated ${shortDate(bill.statement_date)}, payment due ${shortDate(bill.payment_due_date)}.`;
  }
  if (e.is_billed) return "Billed.";
  return e.billing_cycle_number
    ? `Not billed yet. It will appear on the statement when cycle #${e.billing_cycle_number} closes.`
    : "Not billed yet. It will appear on the next statement.";
}

function txnAmountsCard(e) {
  const fx = e.transaction_currency && e.billing_currency && e.transaction_currency !== e.billing_currency
    && e.transaction_amount_paise ? (e.billing_amount_paise / e.transaction_amount_paise) : null;
  // Repayment progress only means something on a debit the customer owes.
  const debit = e.direction === "D" && e.customer_side && e.ledger_code !== "SURPLUS";
  const amount = Math.abs(e.billing_amount_paise ?? e.transaction_amount_paise ?? 0);
  const due = Math.max(0, e.due_amount_paise || 0);
  const settled = debit && amount ? Math.min(amount, Math.max(0, amount - due)) : 0;
  const pct = debit && amount ? Math.round((settled / amount) * 100) : 0;
  return `<section class="card txn-card">
    <h3 class="txn-h">Amounts</h3>
    <dl class="txn-dl">
      <div><dt>Transaction amount</dt><dd class="mono">${money(e.transaction_amount_paise)} <span class="muted">${esc(e.transaction_currency || "INR")}</span></dd></div>
      <div><dt>Billing amount</dt><dd class="mono">${money(e.billing_amount_paise)} <span class="muted">${esc(e.billing_currency || "INR")}</span></dd></div>
      ${fx ? `<div><dt>Conversion rate</dt><dd class="mono">1 ${esc(e.transaction_currency)} = ${fx.toFixed(4)} ${esc(e.billing_currency)}</dd></div>` : ""}
      ${debit ? `<div><dt>Still due</dt><dd class="mono strong">${money(due)}</dd></div>` : ""}
    </dl>
    ${debit && amount ? `<div class="txn-paid" role="img" aria-label="${pct}% repaid">
        <div class="txn-paid-bar"><span style="width:${pct}%"></span></div>
        <div class="txn-paid-legend"><span>${due === 0 ? "Fully repaid" : settled ? `${money(settled)} repaid` : "Nothing repaid yet"}</span><span>${pct}%</span></div>
      </div>` : ""}
  </section>`;
}

function txnTimelineCard(e, auth, stl, bill) {
  const steps = [];
  if (auth) steps.push(["Authorised", auth.authorised_at, `${humanize(auth.channel || "")}${auth.mcc ? ` · MCC ${auth.mcc}` : ""}`]);
  steps.push(["Transaction date", e.transaction_date, ""]);
  if (stl) steps.push(["Settled by merchant", stl.settled_at, stl.batch_ref ? `Batch ${stl.batch_ref}` : ""]);
  steps.push(["Value date", e.value_date, "Interest and ageing count from this date"]);
  steps.push(["Posted to ledger", e.posted_at, ""]);
  if (bill) {
    steps.push([e.direction === "D" ? "Billed" : "Statement it was applied to", bill.statement_date, `Statement #${bill.number ?? bill.bill_number}`]);
    if (e.direction === "D") steps.push(["Payment due", bill.payment_due_date, humanize(bill.bill_status || "")]);
  } else if (!e.is_billed) {
    steps.push(["Billing", null, e.billing_cycle_number ? `Waiting for cycle #${e.billing_cycle_number} to close` : "Waiting for the next statement"]);
  }
  // Chronological, by calendar day; steps without a date yet go last.
  const day = (v) => (v ? String(v).slice(0, 10) : "9999");
  steps.sort((a, b) => (day(a[1]) < day(b[1]) ? -1 : day(a[1]) > day(b[1]) ? 1 : 0));
  const fmt = (v) => (!v ? "Pending" : String(v).length > 10 ? shortDateTime(v) : shortDate(v));
  return `<section class="card txn-card">
    <h3 class="txn-h">Timeline</h3>
    <ol class="txn-tl">${steps.map(([label, when, note]) => `
      <li class="${when ? "done" : "pending"}"><span class="txn-dot" aria-hidden="true"></span>
        <div><div class="txn-tl-row"><span class="strong">${esc(label)}</span><span class="mono muted">${esc(fmt(when))}</span></div>
        ${note ? `<div class="muted txn-note">${esc(note)}</div>` : ""}</div></li>`).join("")}
    </ol>
  </section>`;
}

function txnSourceCard(e, voucher, auth, stl, source) {
  const rows = [];
  if (stl) {
    // Merchant, channel and network details live on the authorisation.
    const merchant = e.merchant_name || auth?.merchant_name;
    if (merchant) rows.push(["Merchant", esc(merchant)]);
    if (auth?.channel) rows.push(["Channel", esc(humanize(auth.channel))]);
    if (auth?.mcc) rows.push(["Merchant category", `<span class="mono">${esc(auth.mcc)}</span>`]);
    rows.push(["Settlement", `<a href="#" class="entity-link" data-drill-kind="stl-detail" data-drill-id="${esc(stl.settlement_id)}">${stl.number ? `#${esc(String(stl.number))}` : "Open"}</a> ${badge(stl.settlement_type || "SETTLEMENT", stl.settlement_type === "REFUND" ? "ok" : "brand")}`]);
    rows.push(["Authorisation", stl.authorisation_id
      ? `<a href="#" class="entity-link" data-drill-kind="auth-detail" data-drill-id="${esc(stl.authorisation_id)}">${auth?.number ? `#${esc(String(auth.number))}` : "Open"}</a>${auth?.status ? ` ${badge(auth.status)}` : ""}`
      : `<span class="muted">Posted without an authorisation</span>`]);
    if (auth?.external_ref) rows.push(["Network reference", `<span class="mono">${esc(auth.external_ref)}</span>`]);
  } else if (voucher) {
    rows.push(["Event", esc(humanize(voucher.event_type || "—"))]);
    if (source) {
      const kind = TXN_DRILL_KIND[source.kind];
      rows.push(["Source", kind && source.target_id
        ? `<a href="#" class="entity-link" data-drill-kind="${kind}" data-drill-id="${esc(source.target_id)}">${esc(humanize(source.type))}</a>`
        : esc(humanize(source.type))]);
    }
  }
  if (e.reversal_of) rows.push(["Reverses", `<a href="#" class="entity-link" data-drill-kind="transaction" data-drill-id="${esc(e.reversal_of)}">Original posting</a>`]);
  if (voucher?.narrative && voucher.narrative !== e.narrative) rows.push(["Voucher note", esc(voucher.narrative)]);
  if (!rows.length) return "";
  return `<section class="card txn-card">
    <h3 class="txn-h">Where it came from</h3>
    <dl class="txn-dl">${rows.map(([k, v]) => `<div><dt>${esc(k)}</dt><dd>${v}</dd></div>`).join("")}</dl>
  </section>`;
}

function txnLegsCard(e, voucher) {
  const legs = voucher?.entries || [];
  if (!legs.length) return "";
  const dr = legs.filter((l) => l.direction === "D").reduce((a, l) => a + (l.billing_amount_paise || 0), 0);
  const cr = legs.filter((l) => l.direction === "C").reduce((a, l) => a + (l.billing_amount_paise || 0), 0);
  const balanced = dr === cr;
  return `<section class="card txn-card txn-wide">
    <div class="txn-h-row"><h3 class="txn-h">Accounting</h3>
      ${balanced ? badge("Balanced", "ok") : badge(`Out by ${money(Math.abs(dr - cr))}`, "bad")}</div>
    <p class="hint" style="margin:2px 0 10px">Voucher ${esc(voucher.voucher_id)} · ${legs.length} line${legs.length === 1 ? "" : "s"}. This posting is highlighted.</p>
    <div class="table-wrap"><table class="data txn-legs">
      <thead><tr><th>Ledger</th><th>Type</th><th class="num">Debit</th><th class="num">Credit</th></tr></thead>
      <tbody>${legs.map((l) => `
        <tr class="${l.entry_id === e.entry_id ? "is-current" : "row-link"}" ${l.entry_id === e.entry_id ? 'aria-current="true"' : `tabindex="0" data-drill-kind="transaction" data-drill-id="${esc(l.entry_id)}"`}>
          <td><div class="strong">${esc(l.ledger_name || humanize(l.ledger_code))}</div><div class="mono muted txn-sub">${esc(l.ledger_code)}</div></td>
          <td>${esc(humanize(l.transaction_code))}</td>
          <td class="num mono">${l.direction === "D" ? money(l.billing_amount_paise) : ""}</td>
          <td class="num mono">${l.direction === "C" ? money(l.billing_amount_paise) : ""}</td></tr>`).join("")}</tbody>
      <tfoot><tr><td colspan="2" class="strong">Total</td><td class="num mono strong">${money(dr)}</td><td class="num mono strong">${money(cr)}</td></tr></tfoot>
    </table></div>
  </section>`;
}

function txnRefsCard(e, voucher) {
  const rows = [
    ["Transaction number", e.number ? `#${e.number}` : null], ["Entry ID", e.entry_id], ["Voucher ID", e.voucher_id],
    ["Transaction code", e.numeric_code ? `${e.numeric_code} · ${e.numeric_code_label || ""}` : e.transaction_code],
    ["Ledger", e.ledger_code], ["Component", e.component], ["Billing cycle", e.billing_cycle_number ? `#${e.billing_cycle_number}` : null],
    ["Operation", voucher?.operation_id],
  ];
  return `<details class="card txn-card txn-wide txn-refs">
    <summary><span class="txn-h">References</span><span class="muted">IDs for audit and support tickets</span></summary>
    <dl class="txn-dl txn-dl-2">${rows.map(([k, v]) => `<div><dt>${esc(k)}</dt><dd>${txnCopy(k, v)}</dd></div>`).join("")}</dl>
  </details>`;
}

function txnActions(e, stl) {
  const acts = typeof txActionButtons === "function" ? txActionButtons(e, stl, { long: true }) : "";
  const bill = e.is_billed && e.bill_id
    ? `<button class="btn btn-secondary" data-drill-kind="bill" data-drill-id="${esc(e.bill_id)}">View bill</button>` : "";
  return acts + bill;
}

async function renderTransactionDetail(panel, entryId) {
  const accountId = state.context.account.account_id;
  panel.innerHTML = typeof skeleton === "function" ? skeleton("table", 6) : "";
  // One read: the server resolves the voucher, settlement, authorisation,
  // bill and source together, always fresh (no client cache to go stale).
  const d = await api(`${CMS}/accounts/${encodeURIComponent(accountId)}/ledger/${encodeURIComponent(entryId)}`);
  if (state.drill?.kind !== "transaction" || state.drill.id !== entryId) return; // navigated away meanwhile
  const { entry: e, voucher, settlement: stl, authorisation: auth, bill, source } = d;

  const debit = e.direction === "D";
  const amount = Math.abs(e.billing_amount_paise ?? e.transaction_amount_paise ?? 0);
  const title = txnTitle(e);
  const chips = [
    `<span class="drcr ${esc(e.direction)}">${debit ? "Debit" : "Credit"}</span>`,
    e.is_billed ? badge("BILLED", "ok") : badge("UNBILLED", "warn"),
    e.reversal_of ? badge("REVERSAL", "bad") : "",
    stl?.settlement_type === "REFUND" ? badge("REFUND", "ok") : "",
  ].join(" ");
  const actions = txnActions(e, stl);

  panel.innerHTML = `<div class="txn">
    <div class="txn-top">
      <button class="btn btn-secondary btn-sm" data-drill-back="1">← Back</button>
      <nav class="txn-crumbs muted" aria-label="Breadcrumb">Transactions <span aria-hidden="true">›</span> <span class="mono">${e.number ? `#${esc(String(e.number))}` : esc(e.entry_id)}</span></nav>
    </div>
    <section class="card txn-hero">
      <div class="txn-hero-main">
        <div class="txn-avatar ${debit ? "D" : "C"}" aria-hidden="true">${esc((title || "?").trim().charAt(0).toUpperCase())}</div>
        <div class="txn-hero-text">
          <h2 class="txn-title">${esc(title)}</h2>
          <div class="muted">${esc(txnKind(e, stl))} · ${esc(shortDate(e.transaction_date || e.value_date))}</div>
          <div class="txn-chips">${chips}</div>
        </div>
        <div class="txn-amount ${debit ? "D" : "C"}">
          <div class="txn-amount-v">${debit ? "" : "−"}${money(amount)}</div>
          ${e.transaction_currency && e.billing_currency && e.transaction_currency !== e.billing_currency
            ? `<div class="muted mono">${money(e.transaction_amount_paise)} ${esc(e.transaction_currency)}</div>` : ""}
        </div>
      </div>
      <p class="txn-summary">${esc(txnEffect(e))} ${esc(txnBillingLine(e, bill))}</p>
      ${actions ? `<div class="txn-actions">${actions}</div>` : ""}
    </section>
    <div class="txn-grid">
      <div class="txn-col">${txnAmountsCard(e)}${txnSourceCard(e, voucher, auth, stl, source)}</div>
      <div class="txn-col">${txnTimelineCard(e, auth, stl, bill)}</div>
      ${txnLegsCard(e, voucher)}
      ${txnRefsCard(e, voucher)}
    </div>
  </div>`;
}

const _renderAccountPanelTxn = renderAccountPanel;
renderAccountPanel = async function renderAccountPanelTxn() {
  const panel = document.getElementById("account-panel");
  // The transactions table links authorisations and settlements under these names.
  if (state.drill?.kind === "authorisation") state.drill = { ...state.drill, kind: "auth-detail" };
  if (state.drill?.kind === "settlement") state.drill = { ...state.drill, kind: "stl-detail" };
  if (panel && state.context && state.drill?.kind === "transaction") {
    try { return await renderTransactionDetail(panel, state.drill.id); } catch (err) {
      panel.innerHTML = `<div class="card">${drillBar("Transaction")}
        <p class="hint" style="margin-top:12px">${err?.code === "NOT_FOUND"
          ? "This transaction no longer exists on this account. Go back and refresh the list."
          : `${esc(err?.message || "Couldn't load this transaction.")} Go back and try again.`}</p></div>`;
      return;
    }
  }
  return _renderAccountPanelTxn();
};

document.addEventListener("click", (ev) => {
  const btn = ev.target.closest("[data-txn-copy]");
  if (!btn) return;
  ev.preventDefault();
  navigator.clipboard?.writeText(btn.dataset.txnCopy).then(() => toast("Copied.", "ok"), () => toast("Couldn't copy. Select the text instead.", "bad"));
});
document.addEventListener("keydown", (ev) => {
  if (ev.key !== "Enter") return;
  const row = ev.target.closest?.(".txn-legs tr[data-drill-kind]");
  if (row) row.click();
});

/* Back retraces links followed from a transaction (another ledger line, the
   bill, the settlement) instead of jumping out to the account tab. */
state.drillTrail = state.drillTrail || [];
document.addEventListener("click", (ev) => {
  const back = ev.target.closest("[data-drill-back]");
  if (back) {
    const here = state.context?.account?.account_id;
    // Steps from another account (the user switched customers) are dropped.
    state.drillTrail = state.drillTrail.filter((t) => t.accountId === here);
    if (!state.drillTrail.length) return;
    ev.preventDefault();
    ev.stopImmediatePropagation();
    const { accountId, ...prev } = state.drillTrail.pop();
    state.drill = prev;
    renderAccountPanel();
    return;
  }
  const link = ev.target.closest(".txn [data-drill-kind]");
  if (link && state.drill?.kind === "transaction") {
    ev.preventDefault();
    state.drillTrail.push({ ...state.drill, accountId: state.context?.account?.account_id });
  } else if (ev.target.closest("[data-drill-kind], [data-account-tab]")) {
    state.drillTrail = []; // a fresh path from a list or tab
  }
}, true);
