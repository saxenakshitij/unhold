/* Workbench layer, loaded after app.js.
   Shell: grouped rail, hash routing, breadcrumbs, command palette (⌘K or /),
   activity drawer, dark mode, keyboard and focus handling, busy buttons.
   New views: Home, Collections, Disputes, Audit Trail, Statement E-mails.
   Function declarations in app.js are global bindings, so reassigning them here
   changes what every caller in app.js gets. */

/* ---------------- small helpers ---------------- */

["PTP", "SMS", "SLA", "PIN", "NOC", "SR", "CSV", "PDF", "UTR", "IFSC"].forEach((a) => ACRONYMS.add(a));

function sparkline(values, { w = 132, h = 30, area = true } = {}) {
  const v = (values || []).map((x) => Number(x) || 0);
  if (v.length < 2) return "";
  const max = Math.max(...v, 1);
  const step = w / (v.length - 1);
  const pts = v.map((y, i) => [i * step, h - 2 - (y / max) * (h - 4)]);
  const line = pts.map((p, i) => `${i ? "L" : "M"}${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(" ");
  const last = pts[pts.length - 1];
  return `<svg class="spark" width="${w}" height="${h}" viewBox="0 0 ${w} ${h}" role="img"
    aria-label="Trend, last value ${v[v.length - 1]}, peak ${max}">
    ${area ? `<path class="area" d="${line} L${w},${h} L0,${h} Z"/>` : ""}
    <path class="line" d="${line}"/><circle cx="${last[0]}" cy="${last[1]}" r="2.4"/></svg>`;
}

function skeleton(kind = "table", rows = 6) {
  if (kind === "kpis") {
    return `<div class="kpis">${Array.from({ length: 4 }, () => `<span class="skel skel-stat"></span>`).join("")}</div>`;
  }
  return `<div class="card" aria-busy="true" aria-label="Loading">
    ${Array.from({ length: rows }, (_, i) => `<span class="skel skel-line" style="width:${92 - (i % 3) * 14}%"></span>`).join("")}</div>`;
}

function emptyCta({ icon = "inbox", title, text = "", cta = "" }) {
  return `<div class="empty-cta"><div class="ico"><svg aria-hidden="true"><use href="#i-${icon}"/></svg></div>
    <h3>${esc(title)}</h3>${text ? `<p>${esc(text)}</p>` : ""}${cta}</div>`;
}

function errorCard(e, retryView) {
  return `<div class="card">${emptyCta({
    icon: "shield", title: "This page could not load",
    text: `${e?.code || "ERROR"}: ${e?.message || "unknown error"}`,
    cta: retryView ? `<button class="btn btn-secondary btn-sm" data-go="${esc(retryView)}">Try again</button>` : "",
  })}</div>`;
}

function dpdClass(dpd) {
  const d = Number(dpd) || 0;
  if (d >= 90) return "d90"; if (d >= 60) return "d60"; if (d >= 30) return "d30"; if (d > 0) return "d1"; return "d0";
}

function durationWords(minutes) {
  const m = Math.abs(Math.round(minutes));
  if (m < 60) return `${m}m`;
  const h = Math.floor(m / 60);
  if (h < 48) return `${h}h ${m % 60 ? `${m % 60}m` : ""}`.trim();
  return `${Math.floor(h / 24)}d ${h % 24}h`;
}

function slaCell(r) {
  const st = r.sla_state;
  if (!st) return `<span class="muted">—</span>`;
  const mins = r.sla_remaining_minutes;
  let text = humanize(st);
  if (st === "BREACHED" && mins != null) text = `Breached ${durationWords(mins)} ago`;
  else if ((st === "ON_TRACK" || st === "AT_RISK") && mins != null) text = `${durationWords(mins)} left`;
  return `<span class="sla ${esc(st)}" title="SLA due ${esc(shortDateTime(r.sla_due_at))}">${esc(text)}</span>`;
}

function ageWords(iso) {
  if (!iso) return "—";
  const mins = (Date.now() - new Date(iso).getTime()) / 60000;
  return `${durationWords(mins)} ago`;
}

function effectPreviewHtml(p) {
  if (!p) return "";
  const rows = (p.effects || []).map((x) =>
    `<div class="list-row"><span class="k">${esc(x.label)}</span><span class="v">${esc(x.value)}</span></div>`).join("");
  const warns = (p.warnings || []).map((w) => `<div class="warnline">⚠ ${esc(w)}</div>`).join("");
  if (!rows && !warns) return "";
  return `<div class="effect-box" aria-label="What approving will do">
    <div class="stat-label" style="margin-bottom:4px">What approving will do</div>${rows}${warns}
    ${p.irreversible ? `<div class="warnline" style="color:var(--red)">This cannot be reversed once executed.</div>` : ""}</div>`;
}

function inrInput(paise) { return paise ? (paise / 100).toFixed(2) : ""; }

function go(view) { setView(view); }

/* ---------------- routing & shell ---------------- */

const VIEW_LOADERS = {
  home: () => renderHome(),
  requests: () => {
    if (state._openingRequest) return;
    state.selectedRequestId = null;
    loadRequests();
  },
  batch: () => { state.selectedDayType = null; renderBatch(); },
  simulator: () => renderSimulator(),
  programs: () => { if (!state.actorSwitching) state.selectedProgramId = null; renderPrograms(); },
  policies: () => { if (!state.actorSwitching) state.selectedPolicyId = null; renderPolicies(); },
  "agent-policies": () => renderAgentPolicies(),
  agents: () => renderAgents(),
  calls: () => {
    if (state._openingCall) return;
    state.selectedCallId = null;
    renderCalls();
  },
  footprint: () => renderFootprint(),
  blocks: () => renderBlocks(),
  collections: () => { if (!state.actorSwitching) state.colAccount = null; renderCollections(); },
  "block-defs": () => renderBlockDefs(),
  operations: () => renderOperations(),
  admin: () => renderAdmin(),
  audit: () => renderAudit(),
  comms: () => renderComms(),
  disputes: () => { if (!state.actorSwitching) state.disputeId = null; renderDisputes(); },
  support: () => {
    if (state.accountId && state.context) {
      if (!$("#account-panel")) renderSupport();
    } else if (!$("#a360-cust-tbody")) {
      renderLanding(state.lastSearchQuery || "");
    }
  },
};

function viewMeta(view) {
  const link = document.querySelector(`.nav-item[data-view="${CSS.escape(view)}"]`);
  const group = link?.closest(".nav-group")?.querySelector(".nav-group-label")?.textContent || "";
  const label = link?.querySelector(".nav-label")?.textContent || humanize(view);
  return { group, label };
}

function routeFor(view) {
  if (view === "support" && state.accountId) return `#/support/${state.accountId}`;
  if (view === "collections" && state.colAccount) return `#/collections/${state.colAccount}`;
  if (view === "disputes" && state.disputeId) return `#/disputes/${state.disputeId}`;
  return `#/${view}`;
}

function syncRoute() {
  const target = routeFor(state.view);
  if (location.hash !== target) history.replaceState(null, "", target);
  renderCrumbs();
}

function renderCrumbs() {
  const host = $("#crumbs");
  if (!host) return;
  const { group, label } = viewMeta(state.view);
  const parts = [];
  if (state.prevView && state.prevView !== state.view) {
    const prevMeta = viewMeta(state.prevView);
    parts.push(`<a href="#/${esc(state.prevView)}" data-crumb-prev="${esc(state.prevView)}" title="Back to ${esc(prevMeta.label)}">&#8592; ${esc(prevMeta.label)}</a>`);
  } else if (group) {
    parts.push(`<a href="#/support" data-crumb-prev="support">${esc(group)}</a>`);
  }
  let tail = "";
  if (state.view === "support" && state.context) {
    tail = `${state.context.customer?.full_name || ""} · #${state.context.account?.number ?? ""}`;
  } else if (state.view === "collections" && state.colAccount && state.colDetail) {
    tail = `${state.colDetail.customer?.name || ""} · #${state.colDetail.account?.number ?? ""}`;
  } else if (state.view === "disputes" && state.disputeId && state.disputeDetail) {
    tail = `Dispute #${state.disputeDetail.dispute?.dispute_number || ""}`;
  } else if (state.view === "programs" && state.creatingProgram) {
    tail = "New Program";
  } else if (state.view === "programs" && state.selectedProgramId) {
    const pr = (state.programs || []).find((p) => p.program_id === state.selectedProgramId);
    tail = pr ? pr.program_name : "Program Detail";
  } else if (state.view === "policies" && state.creatingPolicy) {
    tail = "New Policy";
  } else if (state.view === "policies" && state.selectedPolicyId) {
    const po = (state.policies || []).find((p) => p.policy_id === state.selectedPolicyId);
    tail = po ? (po.policy_name || humanize(po.policy_code)) : "Policy Detail";
  } else if (state.view === "requests" && state.selectedSrId) {
    tail = "Service Request Detail";
  } else if (state.view === "operations" && state.selectedOpsSrId) {
    tail = "Approval Detail";
  } else if (state.view === "blocks" && state.selectedBlockAccountId) {
    tail = "Account Blocks Detail";
  } else if (state.view === "batch" && state.selectedDayType) {
    tail = humanize(state.selectedDayType);
  }
  parts.push(tail ? `<a href="#/${esc(state.view)}" data-crumb-root="1">${esc(label)}</a>` : `<span class="here">${esc(label)}</span>`);
  if (tail) parts.push(`<span class="here">${esc(tail)}</span>`);
  host.innerHTML = parts.join(`<span class="sep">/</span>`);
  document.title = `${tail || label} — Unhold`;
}

function showDenied(view) {
  let sec = document.getElementById("view-denied");
  if (!sec) {
    sec = document.createElement("section");
    sec.id = "view-denied";
    sec.className = "view";
    $(".content").appendChild(sec);
  }
  const { label } = viewMeta(view);
  sec.innerHTML = `<div class="card denied">${emptyCta({
    icon: "lock", title: `${label} is not available to ${currentActor()}`,
    text: "Your role does not include this module. Switch actor, or ask an administrator to grant it in Access Control.",
    cta: `<button class="btn btn-secondary btn-sm" data-go="support">Go to Account 360</button>`,
  })}</div>`;
  document.querySelectorAll(".view").forEach((v) => v.classList.toggle("is-active", v === sec));
}

function defaultLandingView() {
  if (typeof canModule === "function" && canModule("support")) return "support";
  const first = Array.from(document.querySelectorAll(".nav-item[data-view]")).find((n) => !n.hidden);
  return first?.dataset.view || "support";
}

setView = function setViewWB(view, opts = {}) {
  if (!view || view === "home" || !document.getElementById(`view-${view}`)) view = defaultLandingView();
  if (state.view && state.view !== view) state.prevView = state.view;
  state.view = view;
  document.querySelectorAll(".nav-item").forEach((b) => {
    const on = b.dataset.view === view;
    b.classList.toggle("is-active", on);
    if (on) b.setAttribute("aria-current", "page"); else b.removeAttribute("aria-current");
  });
  document.body.dataset.zone = view === "simulator" ? "sandbox" : "";
  if (!canModule(view)) {
    showDenied(view);
    syncRoute();
    return;
  }
  document.querySelectorAll(".view").forEach((v) => v.classList.toggle("is-active", v.id === `view-${view}`));
  if (!opts.noLoad) {
    try { VIEW_LOADERS[view]?.(); } catch (e) { console.error(e); }
  }
  syncRoute();
  if (!opts.keepScroll) window.scrollTo({ top: 0 });
};

setDashboard = function setDashboardWB() { /* dashboards replaced by grouped rail */ };

const _selectAccount = selectAccount;
selectAccount = async function selectAccountWB(accountId) {
  try {
    await _selectAccount(accountId);
  } catch (e) {
    toast(`${e.code || "ERROR"}: ${e.message}`, "error");
    return;
  }
  if (state.view !== "support") setView("support", { noLoad: true });
  syncRoute();
};

async function routeFromHash() {
  const [, view = "support", arg] = (location.hash || "").replace(/^#\/?/, "#/").split("/");
  const target = (!view || view === "home") ? defaultLandingView() : view;
  if (target === "support" && arg) {
    if (arg !== state.accountId || !state.context) {
      setView("support", { noLoad: true });
      $("#support-body").innerHTML = skeleton("table", 8);
      await selectAccount(arg);
    } else setView("support");
    return;
  }
  if (target === "collections" && arg) { state.colAccount = arg; setView("collections", { noLoad: true }); renderCollections(); return; }
  if (target === "disputes" && arg) { state.disputeId = arg; setView("disputes", { noLoad: true }); renderDisputes(); return; }
  if (target === "support" && !arg && state.accountId) {
    state.accountId = null; state.context = null;
    $("#account-chip").textContent = "No account selected";
    $("#account-chip").classList.add("is-empty");
    setView("support", { noLoad: true });
    renderLanding(state.lastSearchQuery || "");
    return;
  }
  setView(target);
}

window.addEventListener("hashchange", () => {
  if (location.hash === routeFor(state.view)) return;
  routeFromHash();
});

document.addEventListener("click", (e) => {
  const navLink = e.target.closest("a.nav-item[data-view]");
  if (navLink && !e.metaKey && !e.ctrlKey) {
    e.preventDefault();
    const v = navLink.dataset.view;
    if (v === "collections") state.colAccount = null;
    if (v === "disputes") state.disputeId = null;
    if (location.hash !== `#/${v}` || state.view !== v) history.pushState(null, "", `#/${v}`);
    if (v === "support" && state.view === "support" && state.accountId) {
      // second click on Account 360 returns to the customer search
      state.accountId = null; state.context = null;
      $("#account-chip").textContent = "No account selected";
      $("#account-chip").classList.add("is-empty");
      renderLanding(state.lastSearchQuery || "");
    }
    setView(v);
    return;
  }
  const goBtn = e.target.closest("[data-go]");
  if (goBtn) {
    e.preventDefault();
    if (goBtn.dataset.goState) Object.assign(state, JSON.parse(goBtn.dataset.goState));
    history.pushState(null, "", `#/${goBtn.dataset.go}`);
    setView(goBtn.dataset.go);
    return;
  }
  const openAcct = e.target.closest("[data-open-acct]");
  if (openAcct) {
    e.preventDefault();
    history.pushState(null, "", `#/support/${openAcct.dataset.openAcct}`);
    selectAccount(openAcct.dataset.openAcct);
    return;
  }
  const prevCrumb = e.target.closest("[data-crumb-prev]");
  if (prevCrumb) {
    e.preventDefault();
    const target = prevCrumb.dataset.crumbPrev || "support";
    state.creatingProgram = false;
    state.creatingPolicy = false;
    state.selectedProgramId = null;
    state.selectedPolicyId = null;
    state.selectedSrId = null;
    state.selectedOpsSrId = null;
    state.selectedBlockAccountId = null;
    state.selectedDayType = null;
    state.colAccount = null;
    state.colDetail = null;
    state.disputeId = null;
    state.disputeDetail = null;
    setView(target);
    return;
  }
  const crumbRoot = e.target.closest("[data-crumb-root]");
  if (crumbRoot) {
    e.preventDefault();
    state.creatingProgram = false;
    state.creatingPolicy = false;
    state.selectedProgramId = null;
    state.selectedPolicyId = null;
    state.selectedSrId = null;
    state.selectedOpsSrId = null;
    state.selectedBlockAccountId = null;
    state.selectedDayType = null;
    if (state.view === "collections") { state.colAccount = null; state.colDetail = null; renderCollections(); syncRoute(); }
    else if (state.view === "disputes") { state.disputeId = null; state.disputeDetail = null; renderDisputes(); syncRoute(); }
    else if (state.view === "programs") { renderPrograms(); syncRoute(); }
    else if (state.view === "policies") { renderPolicies(); syncRoute(); }
    else if (state.view === "requests") { renderRequests(); syncRoute(); }
    else if (state.view === "operations") { renderOperations(); syncRoute(); }
    else if (state.view === "blocks") { renderBlocks(); syncRoute(); }
    else if (state.view === "batch") { renderBatch(); syncRoute(); }
    else if (state.view === "support") { state.accountId = null; state.context = null; location.hash = "#/support"; setView("support"); }
  }
});

/* access: hide empty groups, keep counts fresh */
const _loadActorAccess = loadActorAccess;
loadActorAccess = async function loadActorAccessWB() {
  await _loadActorAccess();
  document.querySelectorAll(".nav-group").forEach((g) => {
    g.hidden = !Array.from(g.querySelectorAll(".nav-item")).some((i) => !i.hidden);
  });
};

$("#operator-select")?.addEventListener("change", () => {
  state.actorSwitching = true;
  setTimeout(() => { state.actorSwitching = false; }, 1500);
}, true);
$("#operator-select")?.addEventListener("change", () => { refreshCounts(); });

async function refreshCounts() {
  try {
    const h = await api(`${CMS}/home`);
    state.homeData = h;
    const set = (view, n, alert = false) => {
      const el = document.querySelector(`[data-count="${view}"]`);
      if (!el) return;
      el.hidden = !n;
      el.textContent = n > 99 ? "99+" : String(n);
      el.classList.toggle("is-alert", alert);
    };
    set("operations", h.requests.approvals_waiting);
    set("requests", h.requests.sla_breached || h.requests.assigned_to_me, Boolean(h.requests.sla_breached));
    set("collections", h.collections.actions_due || h.collections.ptp_broken, Boolean(h.collections.ptp_broken));
    set("disputes", h.disputes.open);
  } catch { /* counts are a convenience */ }
}

/* ---------------- rail collapse & theme ---------------- */

$("#rail-toggle")?.addEventListener("click", () => {
  const root = document.documentElement;
  const narrow = window.matchMedia("(max-width: 1280px)").matches;
  const collapsedNow = root.dataset.rail === "collapsed" || (narrow && root.dataset.rail !== "expanded");
  root.dataset.rail = collapsedNow ? "expanded" : "collapsed";
  try { localStorage.setItem("unhold.rail", root.dataset.rail); } catch { /* ignore */ }
});

function applyThemeIcon() {
  const dark = document.documentElement.dataset.theme === "dark";
  const use = $("#theme-toggle use");
  if (use) use.setAttribute("href", dark ? "#i-sun" : "#i-moon");
  $("#theme-toggle")?.setAttribute("aria-pressed", String(dark));
}
function toggleTheme() {
  const root = document.documentElement;
  root.dataset.theme = root.dataset.theme === "dark" ? "light" : "dark";
  try { localStorage.setItem("unhold.theme", root.dataset.theme); } catch { /* ignore */ }
  applyThemeIcon();
}
$("#theme-toggle")?.addEventListener("click", toggleTheme);
applyThemeIcon();

/* ---------------- busy state on mutating buttons ---------------- */

let lastClicked = { el: null, at: 0 };
let lastSubmitter = { el: null, at: 0 };
document.addEventListener("click", (e) => {
  const b = e.target.closest("button");
  if (b) lastClicked = { el: b, at: Date.now() };
}, true);
document.addEventListener("submit", (e) => {
  lastSubmitter = { el: e.submitter || e.target.querySelector("[type=submit],button:not([type])"), at: Date.now() };
}, true);

const _api = api;
api = async function apiWB(path, options = {}) {
  const method = (options.method || "GET").toUpperCase();
  if (method === "GET") return _api(path, options);
  const now = Date.now();
  const btn = (lastSubmitter.el && now - lastSubmitter.at < 4000 && document.contains(lastSubmitter.el)) ? lastSubmitter.el
    : (lastClicked.el && now - lastClicked.at < 4000 && document.contains(lastClicked.el)) ? lastClicked.el : null;
  if (btn) { btn.disabled = true; btn.setAttribute("aria-busy", "true"); }
  try {
    const out = await _api(path, options);
    setTimeout(refreshCounts, 50);
    return out;
  } finally {
    if (btn) { btn.disabled = false; btn.removeAttribute("aria-busy"); }
  }
};

/* ---------------- keyboard: menus, tabs, modals ---------------- */

const FOCUSABLE = 'a[href],button:not([disabled]),input:not([disabled]):not([type=hidden]),select:not([disabled]),textarea:not([disabled]),[tabindex]:not([tabindex="-1"])';
let lastFocusBeforeModal = null;

function topLayer() {
  const cmdk = $("#cmdk");
  if (cmdk && !cmdk.hidden) return cmdk;
  const confirm = document.getElementById("confirm-modal");
  if (confirm && !confirm.hidden) return confirm;
  const modal = $("#modal");
  if (modal && !modal.hidden) return modal;
  const drawer = $("#drawer");
  if (drawer && !drawer.hidden) return drawer;
  return null;
}

new MutationObserver(() => {
  const layer = topLayer();
  if (layer && !layer.contains(document.activeElement)) {
    if (!lastFocusBeforeModal) lastFocusBeforeModal = document.activeElement;
    setTimeout(() => {
      const first = layer.querySelector("input:not([type=hidden]):not([readonly]),select,textarea") || layer.querySelector(FOCUSABLE);
      first?.focus();
    }, 0);
  } else if (!layer && lastFocusBeforeModal) {
    if (document.contains(lastFocusBeforeModal)) lastFocusBeforeModal.focus();
    lastFocusBeforeModal = null;
  }
}).observe(document.body, { attributes: true, subtree: true, attributeFilter: ["hidden"], childList: true });

let _gChordUntil = 0;
const G_CHORDS = {
  a: "support", r: "requests", o: "operations",
  c: "collections", d: "disputes", f: "offers", p: "policies", v: "agents",
};

function openShortcutsModal() {
  showHtmlModal("Keyboard shortcuts", `
    <div class="kbd-grid">
      <div class="kbd-group">
        <h3>Navigation</h3>
        <div class="kbd-row"><span>Command palette</span><span class="kbd-keys"><kbd>⌘</kbd><kbd>K</kbd> or <kbd>/</kbd></span></div>
        <div class="kbd-row"><span>Go to Account 360</span><span class="kbd-keys"><kbd>G</kbd><kbd>A</kbd></span></div>
        <div class="kbd-row"><span>Go to Service Requests</span><span class="kbd-keys"><kbd>G</kbd><kbd>R</kbd></span></div>
        <div class="kbd-row"><span>Go to Approvals &amp; Back Office</span><span class="kbd-keys"><kbd>G</kbd><kbd>O</kbd></span></div>
        <div class="kbd-row"><span>Go to Collections</span><span class="kbd-keys"><kbd>G</kbd><kbd>C</kbd></span></div>
        <div class="kbd-row"><span>Go to Disputes</span><span class="kbd-keys"><kbd>G</kbd><kbd>D</kbd></span></div>
        <div class="kbd-row"><span>Go to Offers</span><span class="kbd-keys"><kbd>G</kbd><kbd>F</kbd></span></div>
        <div class="kbd-row"><span>Go to Policies</span><span class="kbd-keys"><kbd>G</kbd><kbd>P</kbd></span></div>
        <div class="kbd-row"><span>Go to Voice Agents</span><span class="kbd-keys"><kbd>G</kbd><kbd>V</kbd></span></div>
      </div>
      <div class="kbd-group">
        <h3>Workspace &amp; Dialogs</h3>
        <div class="kbd-row"><span>Collapse / expand sidebar</span><span class="kbd-keys"><kbd>[</kbd></span></div>
        <div class="kbd-row"><span>Keyboard shortcuts</span><span class="kbd-keys"><kbd>?</kbd></span></div>
        <div class="kbd-row"><span>Close modal, drawer, or menu</span><span class="kbd-keys"><kbd>Esc</kbd></span></div>
        <div class="kbd-row"><span>Move between tabs</span><span class="kbd-keys"><kbd>←</kbd><kbd>→</kbd></span></div>
        <div class="kbd-row"><span>Navigate palette / menus</span><span class="kbd-keys"><kbd>↑</kbd><kbd>↓</kbd><kbd>↵</kbd></span></div>
      </div>
    </div>
  `);
}

$("#shortcuts-open")?.addEventListener("click", openShortcutsModal);
$("#account-chip")?.addEventListener("click", async () => {
  const el = $("#account-chip");
  if (!el || el.classList.contains("is-empty")) return;
  const text = (state.context?.account?.number != null ? String(state.context.account.number) : el.textContent.trim());
  if (!text) return;
  try {
    await navigator.clipboard.writeText(text);
    toast(`Copied ${text}`, "ok");
  } catch { /* clipboard unavailable */ }
});

document.addEventListener("keydown", (e) => {
  const typing = /^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement?.tagName) || document.activeElement?.isContentEditable;
  if ((e.key === "k" && (e.metaKey || e.ctrlKey)) || (e.key === "/" && !typing && !topLayer())) {
    e.preventDefault();
    openPalette();
    return;
  }
  if (!typing && !topLayer() && !e.metaKey && !e.ctrlKey && !e.altKey) {
    if (e.key === "?") {
      e.preventDefault();
      openShortcutsModal();
      return;
    }
    if (e.key === "[") {
      e.preventDefault();
      $("#rail-toggle")?.click();
      return;
    }
    const k = e.key.toLowerCase();
    if (_gChordUntil && Date.now() < _gChordUntil && G_CHORDS[k]) {
      e.preventDefault();
      _gChordUntil = 0;
      const target = G_CHORDS[k];
      history.pushState(null, "", `#/${target}`);
      setView(target);
      return;
    }
    if (k === "g") {
      _gChordUntil = Date.now() + 900;
      return;
    }
    _gChordUntil = 0;
  }
  if (e.key === "Escape") {
    const openMenu = document.querySelector(".dropdown-menu:not([hidden])");
    if (openMenu) {
      openMenu.hidden = true;
      document.querySelector(`[data-dropdown-toggle="${openMenu.id}"]`)?.focus();
      return;
    }
    const layer = topLayer();
    if (layer?.id === "cmdk") closePalette();
    else if (layer?.id === "confirm-modal") layer.querySelector("[data-confirm-cancel]")?.click();
    else if (layer?.id === "modal") closeModal();
    else if (layer?.id === "drawer") closeDrawer();
    return;
  }
  if (e.key === "Tab") {
    const layer = topLayer();
    if (!layer) return;
    const items = Array.from(layer.querySelectorAll(FOCUSABLE)).filter((x) => x.offsetParent !== null);
    if (!items.length) return;
    const first = items[0]; const last = items[items.length - 1];
    if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
    return;
  }
  const menu = document.activeElement?.closest?.(".dropdown-menu");
  if (menu && (e.key === "ArrowDown" || e.key === "ArrowUp" || e.key === "Home" || e.key === "End")) {
    e.preventDefault();
    const items = Array.from(menu.querySelectorAll(".dropdown-item"));
    const i = items.indexOf(document.activeElement);
    const next = e.key === "Home" ? 0 : e.key === "End" ? items.length - 1
      : (i + (e.key === "ArrowDown" ? 1 : -1) + items.length) % items.length;
    items[next]?.focus();
    return;
  }
  const toggle = document.activeElement?.closest?.("[data-dropdown-toggle]");
  if (toggle && e.key === "ArrowDown") {
    e.preventDefault();
    const m = document.getElementById(toggle.dataset.dropdownToggle);
    if (m) { m.hidden = false; m.querySelector(".dropdown-item")?.focus(); }
    return;
  }
  const tab = document.activeElement?.closest?.("[data-account-tab],.tab,[role=tab]");
  if (tab && (e.key === "ArrowRight" || e.key === "ArrowLeft")) {
    const sibs = Array.from(tab.parentElement.querySelectorAll(":scope > button"));
    const i = sibs.indexOf(tab);
    if (i < 0) return;
    e.preventDefault();
    const next = sibs[(i + (e.key === "ArrowRight" ? 1 : -1) + sibs.length) % sibs.length];
    next.focus();
    next.click();
    setTimeout(() => {
      const same = next.dataset.accountTab ? document.querySelector(`[data-account-tab="${next.dataset.accountTab}"]`) : null;
      same?.focus();
    }, 60);
  }
});

/* open dropdown → focus first item */
document.addEventListener("click", (e) => {
  const t = e.target.closest("[data-dropdown-toggle]");
  if (!t) return;
  t.setAttribute("aria-haspopup", "menu");
  setTimeout(() => {
    const m = document.getElementById(t.dataset.dropdownToggle);
    t.setAttribute("aria-expanded", String(Boolean(m && !m.hidden)));
    if (m && !m.hidden) { m.setAttribute("role", "menu"); m.querySelectorAll(".dropdown-item").forEach((x) => x.setAttribute("role", "menuitem")); }
  }, 0);
});

/* ---------------- command palette ---------------- */

const PALETTE = { items: [], sel: 0, customers: null, seq: 0 };

async function paletteCustomers() {
  if (PALETTE.customers) return PALETTE.customers;
  const data = await api(`${CRM}/customers?limit=200`).catch(() => ({ items: [] }));
  const programs = await api(`${CMS}/programs`).catch(() => ({ items: [] }));
  const progName = Object.fromEntries((programs.items || []).map((p) => [p.program_id, p.program_name]));
  PALETTE.customers = [];
  for (const c of data.items || []) {
    for (const a of c.accounts || []) {
      PALETTE.customers.push({
        kind: "account", title: c.name, meta: `#${a.number}`,
        sub: `${progName[c.program_id] || c.program_id} · ${c.mobile || ""} · ${c.cif || ""}`,
        hay: `${c.name} ${c.mobile} ${c.cif} ${c.email || ""} ${a.number} ${c.number}`.toLowerCase(),
        run: () => { history.pushState(null, "", `#/support/${a.account_id}`); selectAccount(a.account_id); },
      });
    }
  }
  return PALETTE.customers;
}

function paletteCommands() {
  const views = Array.from(document.querySelectorAll(".nav-item[data-view]")).filter((n) => !n.hidden).map((n) => ({
    kind: "view", title: n.querySelector(".nav-label").textContent, sub: n.querySelector(".nav-hint")?.textContent || "",
    meta: n.closest(".nav-group")?.querySelector(".nav-group-label")?.textContent || "",
    hay: `${n.textContent} go open`.toLowerCase(),
    run: () => { history.pushState(null, "", `#/${n.dataset.view}`); setView(n.dataset.view); },
  }));
  const cmds = [
    { title: "Starter Guide: How to use Unhold", sub: "Interactive walkthrough, personas, and test scenarios", run: openStarterGuide },
    { title: "Toggle dark mode", sub: "Switch between light and dark", run: toggleTheme },
    { title: "Toggle sidebar rail", sub: "Collapse or expand navigation ([)", run: () => $("#rail-toggle")?.click() },
    { title: "Keyboard shortcuts", sub: "View all navigation chords and hotkeys (?)", run: openShortcutsModal },
    { title: "Raise a service request", sub: "Open the request form", run: () => { setView("requests"); setTimeout(() => showNewRequestForm?.(), 200); } },
    { title: "My requests", sub: "Requests assigned to me", run: () => { state.srQuick = "mine"; setView("requests"); } },
    { title: "SLA breaches", sub: "Requests past their SLA", run: () => { state.srQuick = "breached"; setView("requests"); } },
    { title: "Collections: my queue", sub: "Delinquent accounts assigned to me", run: () => { state.colScope = "mine"; state.colAccount = null; setView("collections"); } },
  ].map((c) => ({ ...c, kind: "command", meta: "Action", hay: `${c.title} ${c.sub}`.toLowerCase() }));
  return { views, cmds };
}

async function paletteSearch(q) {
  const seq = ++PALETTE.seq;
  const query = q.trim().toLowerCase();
  const { views, cmds } = paletteCommands();
  const match = (x) => !query || query.split(/\s+/).every((t) => x.hay.includes(t));
  const sections = [];
  const accts = (await paletteCustomers()).filter(match).slice(0, query ? 8 : 5);
  if (seq !== PALETTE.seq) return;
  if (/^#?\d{3,}$/.test(query)) {
    const found = await api(`${CMS}/search?q=${encodeURIComponent(query.replace("#", ""))}`).catch(() => null);
    if (seq !== PALETTE.seq) return;
    const m = found?.match;
    if (m) {
      sections.push(["Record", [{
        kind: "record", title: `${humanize(m.kind)} #${m.number}`, sub: m.record_id || "", meta: "Open",
        run: () => {
          if (m.kind === "SERVICE_REQUEST" && m.record_id) { setView("requests"); setTimeout(() => openRequest(m.record_id), 150); }
          else if (m.account_id) { history.pushState(null, "", `#/support/${m.account_id}`); selectAccount(m.account_id); }
        },
      }]]);
    }
  }
  if (accts.length) sections.push(["Accounts", accts]);
  const v = views.filter(match).slice(0, query ? 6 : 18);
  if (v.length) sections.push(["Go to", v]);
  const c = cmds.filter(match);
  if (c.length) sections.push(["Actions", c]);
  PALETTE.items = sections.flatMap(([, items]) => items);
  PALETTE.sel = 0;
  const list = $("#cmdk-list");
  if (!list) return;
  let idx = 0;
  list.innerHTML = sections.length ? sections.map(([name, items]) => `
    <div class="cmdk-section" role="presentation">${esc(name)}</div>
    ${items.map((it) => `<div class="cmdk-item" role="option" id="cmdk-opt-${idx}" data-idx="${idx++}" aria-selected="false">
      <div><div class="t">${esc(it.title)}</div><div class="muted" style="font-size:11.5px">${esc(it.sub || "")}</div></div>
      <span class="m">${esc(it.meta || "")}</span></div>`).join("")}`).join("")
    : `<div class="empty-cta" style="padding:24px"><p>No match for “${esc(q)}”. Try a name, mobile, CIF or account number.</p></div>`;
  paintPaletteSel();
}

function paintPaletteSel() {
  document.querySelectorAll(".cmdk-item").forEach((n) => n.setAttribute("aria-selected", String(Number(n.dataset.idx) === PALETTE.sel)));
  const cur = document.getElementById(`cmdk-opt-${PALETTE.sel}`);
  cur?.scrollIntoView({ block: "nearest" });
  $("#cmdk-input")?.setAttribute("aria-activedescendant", cur ? cur.id : "");
}

function openPalette() {
  const host = $("#cmdk");
  host.innerHTML = `<div class="cmdk" role="dialog" aria-modal="true" aria-label="Search and commands">
    <input id="cmdk-input" class="cmdk-input" placeholder="Search customers, accounts, #numbers, pages and actions…"
      autocomplete="off" role="combobox" aria-expanded="true" aria-controls="cmdk-list" />
    <div id="cmdk-list" class="cmdk-list" role="listbox"></div>
    <div class="cmdk-foot"><span><kbd>↑</kbd> <kbd>↓</kbd> move</span><span><kbd>↵</kbd> open</span><span><kbd>esc</kbd> close</span></div>
  </div>`;
  host.hidden = false;
  const input = $("#cmdk-input");
  input.focus();
  let t = null;
  input.addEventListener("input", () => { clearTimeout(t); t = setTimeout(() => paletteSearch(input.value), 120); });
  input.addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      const n = PALETTE.items.length || 1;
      PALETTE.sel = (PALETTE.sel + (e.key === "ArrowDown" ? 1 : -1) + n) % n;
      paintPaletteSel();
    } else if (e.key === "Enter") {
      e.preventDefault();
      const it = PALETTE.items[PALETTE.sel];
      if (it) { closePalette(); it.run(); }
    }
  });
  paletteSearch("");
}

function closePalette() { const h = $("#cmdk"); h.hidden = true; h.innerHTML = ""; }

$("#cmdk-open")?.addEventListener("click", openPalette);
document.addEventListener("click", (e) => {
  if (e.target.id === "cmdk") { closePalette(); return; }
  const item = e.target.closest(".cmdk-item");
  if (item) { const it = PALETTE.items[Number(item.dataset.idx)]; closePalette(); it?.run(); }
});
document.addEventListener("mousemove", (e) => {
  const item = e.target.closest?.(".cmdk-item");
  if (item && Number(item.dataset.idx) !== PALETTE.sel) { PALETTE.sel = Number(item.dataset.idx); paintPaletteSel(); }
});

/* ---------------- interactive starter guide ---------------- */

function openStarterGuide(tab = "quickstart") {
  const tabs = [
    ["quickstart", "Quick Start (5 Steps)"],
    ["personas", "Personas & Roles"],
    ["scenarios", "Demo Customers"],
  ];
  let content = "";
  if (tab === "quickstart") {
    content = `
      <p class="hint" style="margin:0 0 14px">Unhold pairs a real double-entry <strong>Credit Core</strong> (Credit Cards, Credit Lines, Personal Loans) with <strong>Gemini Live</strong> multilingual voice agents. Follow these 5 steps to experience the entire product:</p>
      <div class="guide-steps">
        <div class="guide-step">
          <div class="guide-num">1</div>
          <div class="guide-body">
            <h4>Explore a Live Customer in Account 360</h4>
            <p>Search any seeded customer to view live balances, limit utilisation, billing statements, EMI loans, cards, and active offers — or take actions like Fee Waiver, Supplementary/Add-On Card, and Card Block.</p>
          </div>
          <button class="btn btn-secondary btn-sm" data-guide-go="support">Open →</button>
        </div>
        <div class="guide-step">
          <div class="guide-num">2</div>
          <div class="guide-body">
            <h4>Test a Live Multilingual Inbound Voice Call</h4>
            <p>Open the <strong>Consumer App</strong> (<code>/app/</code>), sign in with any customer mobile, and tap <strong>Call Support</strong> — or use <strong>Inbound Agents → Voice Footprint</strong>. Speak in English, Hindi, or Punjabi; the agent verifies KBA, checks policies live, and executes real core actions.</p>
          </div>
          <div class="btn-row">
            <a class="btn btn-sm" href="/app/" target="_blank" rel="noreferrer">Consumer App ↗</a>
            <button class="btn btn-secondary btn-sm" data-guide-go="footprint">Footprint →</button>
          </div>
        </div>
        <div class="guide-step">
          <div class="guide-num">3</div>
          <div class="guide-body">
            <h4>Trigger an Outbound WhatsApp-Style Campaign Call</h4>
            <p>Go to <strong>Offers</strong> or <strong>Collections</strong> and click <strong>Test Call</strong> (or open <strong>Outbound Agents → Voice Footprint</strong> and click <strong>Ring app</strong>). The customer's Consumer App rings full-screen like WhatsApp so they can accept and speak live with the outbound Gemini specialist.</p>
          </div>
          <div class="btn-row">
            <button class="btn btn-secondary btn-sm" data-guide-go="offers">Offers →</button>
            <button class="btn btn-secondary btn-sm" data-guide-go="cv-footprint">Outbound →</button>
          </div>
        </div>
        <div class="guide-step">
          <div class="guide-num">4</div>
          <div class="guide-body">
            <h4>Inspect Recordings, Tool Traces &amp; Maker-Checker Approvals</h4>
            <p>Review smooth two-track call audio, full transcripts, mood/CSAT, and every core tool call in <strong>Voice Sessions</strong> (Inbound &amp; Outbound). Approve NSTP requests in <strong>Approvals &amp; Back Office</strong>.</p>
          </div>
          <div class="btn-row">
            <button class="btn btn-secondary btn-sm" data-guide-go="calls">Inbound Sessions →</button>
            <button class="btn btn-secondary btn-sm" data-guide-go="operations">Approvals →</button>
          </div>
        </div>
        <div class="guide-step">
          <div class="guide-num">5</div>
          <div class="guide-body">
            <h4>Configure Policies, RBAC Personas &amp; Time-Travel Books</h4>
            <p>Edit deterministic fee/loan rules in <strong>Policies</strong>, agent instructions in <strong>Agent Policies</strong>, role permissions in <strong>Access Control</strong>, or advance billing cycles in <strong>Book Simulator</strong>.</p>
          </div>
          <div class="btn-row">
            <button class="btn btn-secondary btn-sm" data-guide-go="agent-policies">Agent Policies →</button>
            <button class="btn btn-secondary btn-sm" data-guide-go="admin">Access Control →</button>
          </div>
        </div>
      </div>`;
  } else if (tab === "personas") {
    content = `
      <p class="hint" style="margin:0 0 12px">Click <strong>Sign out</strong> in the top-right pill to switch between 11 pre-configured RBAC personas (workspace password: <code>unhold2026</code> or 1-click quick sign-in):</p>
      <div class="table-wrap"><table class="data compact">
        <thead><tr><th>Persona / User</th><th>Role &amp; Team</th><th>Best Used For</th></tr></thead>
        <tbody>
          <tr><td class="strong">admin / neha.kapoor</td><td>Platform Admin</td><td>Full access across every module, RBAC, and voice studio</td></tr>
          <tr><td class="strong">priya.sharma / crm.agent</td><td>Support Agent</td><td>Account 360 lookup, service requests, card lock, waivers</td></tr>
          <tr><td class="strong">vikram.nair / ops.approver</td><td>Operations Approver</td><td>Maker-checker NSTP approvals, chargebacks, direct postings</td></tr>
          <tr><td class="strong">manish.tiwari / kavita.joshi</td><td>Collections Manager / Agent</td><td>Delinquent queues, PTPs, OTS, Collections outbound calls</td></tr>
          <tr><td class="strong">meera.menon / arjun.malhotra</td><td>Offers &amp; Growth Manager</td><td>Generating PL/EMI/CLI offers &amp; running Offer Calls campaigns</td></tr>
          <tr><td class="strong">aditya.kulkarni / sana.khan</td><td>AI &amp; Voice Ops Lead</td><td>Inbound &amp; Outbound Voice Studios, Agent Policies, Call QA</td></tr>
          <tr><td class="strong">kiran.desai / rajeshwari.bose</td><td>Product Maker / Checker</td><td>Drafting vs approving credit programs &amp; policy versions</td></tr>
          <tr><td class="strong">sunil.chatterjee</td><td>Compliance Viewer</td><td>Read-only review of accounts, policies &amp; voice sessions</td></tr>
        </tbody>
      </table></div>`;
  } else {
    content = `
      <p class="hint" style="margin:0 0 12px">Sign into the <strong>Consumer App</strong> (<code>/app/</code>) with any of these pre-seeded mobile numbers (OTP is auto-shown in demo mode) to test live inbound or outbound calls:</p>
      <div class="table-wrap"><table class="data compact">
        <thead><tr><th>Scenario</th><th>Customer</th><th>Mobile (click to copy)</th><th>What to Try</th></tr></thead>
        <tbody>
          <tr><td><span class="badge ok">Prime + Rewards</span></td><td>Aarav Mehta</td><td><button class="copy-chip mono" data-guide-copy="9810012345">9810012345</button></td><td>Balance, pending auth hold, rewards, UPI status</td></tr>
          <tr><td><span class="badge warn">Waiver + Card Servicing</span></td><td>Arjun Kapoor</td><td><button class="copy-chip mono" data-guide-copy="9813344556">9813344556</button></td><td>Late fee waiver, Supplementary vs Add-On Card, EMI conversion</td></tr>
          <tr><td><span class="badge brand">Loan Offers Outbound</span></td><td>Raghavendra Kulkarni</td><td><button class="copy-chip mono" data-guide-copy="9816677889">9816677889</button></td><td>Active ₹2.5L Personal Loan &amp; ₹48k EMI offer — test Offer Calls!</td></tr>
          <tr><td><span class="badge bad">Collections Calling</span></td><td>Nandini Choudhary</td><td><button class="copy-chip mono" data-guide-copy="9817788990">9817788990</button></td><td>30-59 DPD overdue account — test Collections Voice ring!</td></tr>
          <tr><td><span class="badge plain">Closed / NOC Ready</span></td><td>Shreya Banerjee</td><td><button class="copy-chip mono" data-guide-copy="9815566778">9815566778</button></td><td>Request NOC / Closure Certificate on a cleanly closed card</td></tr>
        </tbody>
      </table></div>`;
  }
  showHtmlModal("Unhold Starter Guide", `
    <div class="tabs" style="margin-bottom:16px">
      ${tabs.map(([k, lbl]) => `<button type="button" class="tab ${tab === k ? "is-active" : ""}" data-guide-tab="${k}">${lbl}</button>`).join("")}
    </div>
    ${content}
  `);
}

$("#guide-open")?.addEventListener("click", () => openStarterGuide("quickstart"));
document.addEventListener("click", async (e) => {
  const gtab = e.target.closest("[data-guide-tab]");
  if (gtab) { openStarterGuide(gtab.dataset.guideTab); return; }
  const ggo = e.target.closest("[data-guide-go]");
  if (ggo) {
    closeModal();
    const target = ggo.dataset.guideGo;
    history.pushState(null, "", `#/${target}`);
    setView(target);
    return;
  }
  const gcopy = e.target.closest("[data-guide-copy]");
  if (gcopy) {
    const val = gcopy.dataset.guideCopy;
    try { await navigator.clipboard.writeText(val); toast(`Copied ${val}`, "ok"); } catch { /* ignore */ }
  }
});
document.addEventListener("keydown", (e) => {
  if (e.key !== "Enter" && e.key !== " ") return;
  const el = e.target.closest?.(".mini-row[role=button],tr.row-link,[data-pick-account]");
  if (el && document.activeElement === el) { e.preventDefault(); el.click(); }
});

/* ---------------- Home ---------------- */

function miniRequestRow(r) {
  return `<div class="mini-row" role="button" tabindex="0" data-home-sr="${esc(r.service_request_id)}">
    <div class="grow"><div class="t">${esc(shortRequestType(r.type))} <span class="muted mono">#${esc(r.number)}</span></div>
      <div class="s">${esc(humanize(r.status))} · raised by ${esc(r.created_by)}${r.assigned_to ? ` · owner ${esc(r.assigned_to)}` : ""}</div></div>
    ${slaCell(r)}</div>`;
}

async function renderHome() {
  const body = $("#home-body");
  if (!body) return;
  if (!state.homeData) body.innerHTML = skeleton("kpis") + skeleton("table", 6);
  try {
    const h = await api(`${CMS}/home`);
    state.homeData = h;
    const t = h.trends;
    const series = (k) => t[k].map((x) => x.value);
    const recents = state.recent || [];
    const kpi = (cls, label, value, note, go, goState, spark = "") => `
      <button class="kpi ${cls}" data-go="${go}" ${goState ? `data-go-state='${esc(JSON.stringify(goState))}'` : ""}>
        <span class="l">${esc(label)}</span><span class="v">${value}</span><span class="n">${note}</span>${spark}</button>`;
    body.innerHTML = `
      <div class="kpis">
        ${canModule("operations") ? kpi(h.requests.approvals_waiting ? "warn" : "", "Approvals waiting on you", h.requests.approvals_waiting, "Raised by someone else; needs a checker", "operations", { opsScope: "mine" }) : ""}
        ${kpi("", "Assigned to me", h.requests.assigned_to_me, `${h.requests.open} open across the book`, "requests", { srQuick: "mine" }, sparkline(series("requests")))}
        ${kpi(h.requests.sla_breached ? "bad" : "ok", "SLA breached", h.requests.sla_breached, `${h.requests.sla_at_risk} more at risk`, "requests", { srQuick: "breached" })}
        ${canModule("collections") ? kpi(h.collections.ptp_broken ? "bad" : "", "Collections follow-ups", h.collections.actions_due + h.collections.ptp_broken, `${h.collections.ptp_broken} broken promises · ${money(h.collections.overdue_paise)} overdue`, "collections", { colScope: "due" }) : ""}
        ${canModule("disputes") ? kpi("", "Open disputes", h.disputes.open, `${money(h.disputes.amount_paise)} in dispute`, "disputes") : ""}
      </div>
      <div class="two-col">
        <div class="grid" style="gap:16px">
          <div class="card">
            <div class="card-head"><h2>Needs attention</h2><span class="muted">SLA breached or at risk</span></div>
            ${h.requests.urgent.length ? `<div class="mini-list">${h.requests.urgent.map(miniRequestRow).join("")}</div>`
              : emptyCta({ icon: "check", title: "Nothing is close to breaching", text: "Requests at risk of missing their SLA will appear here." })}
          </div>
          ${canModule("operations") ? `<div class="card">
            <div class="card-head"><h2>Waiting for your approval</h2>
              <button class="btn btn-secondary btn-sm" data-go="operations" data-go-state='{"opsScope":"mine"}'>Open approvals</button></div>
            ${h.requests.approvals.length ? `<div class="mini-list">${h.requests.approvals.map(miniRequestRow).join("")}</div>`
              : emptyCta({ icon: "check", title: "No approvals waiting", text: "Requests raised by other operators that need a checker show up here." })}
          </div>` : ""}
          <div class="card">
            <div class="card-head"><h2>My requests</h2>
              <button class="btn btn-secondary btn-sm" data-go="requests" data-go-state='{"srQuick":"mine"}'>See all</button></div>
            ${h.requests.mine.length ? `<div class="mini-list">${h.requests.mine.map(miniRequestRow).join("")}</div>`
              : emptyCta({ icon: "inbox", title: "Nothing assigned to you", text: "Pick up a request from your team's queue to own it.", cta: `<button class="btn btn-sm" data-go="requests" data-go-state='{"srQuick":"unassigned"}'>Show unassigned requests</button>` })}
          </div>
        </div>
        <div class="grid" style="gap:16px">
          <div class="card">
            <div class="card-head"><h2>Book activity · 14 days</h2></div>
            <div class="mini-list">
              <div class="mini-row" style="cursor:default"><div class="grow"><div class="t">Repayments received</div>
                <div class="s">${money(series("repayments_paise").reduce((a, b) => a + b, 0))} in 14 days</div></div>${sparkline(series("repayments_paise"))}</div>
              <div class="mini-row" style="cursor:default"><div class="grow"><div class="t">Service requests raised</div>
                <div class="s">${series("requests").reduce((a, b) => a + b, 0)} in 14 days</div></div>${sparkline(series("requests"))}</div>
              <div class="mini-row" style="cursor:default"><div class="grow"><div class="t">Operations recorded</div>
                <div class="s">${series("operations").reduce((a, b) => a + b, 0)} in 14 days</div></div>${sparkline(series("operations"))}</div>
            </div>
          </div>
          <div class="card">
            <div class="card-head"><h2>Batch</h2>${h.batch ? badge(h.batch.status) : ""}</div>
            ${h.batch ? `<div class="list-row"><span class="k">Business date</span><span class="v">${shortDate(h.batch.business_date)} · ${esc(humanize(h.batch.day_type))}</span></div>
              <div class="list-row"><span class="k">EOD completed</span><span class="v">${shortDateTime(h.batch.eod_completed_at)}</span></div>
              <div class="list-row"><span class="k">SOD completed</span><span class="v">${shortDateTime(h.batch.sod_completed_at)}</span></div>`
              : emptyCta({ icon: "clock", title: "No live batch run yet", text: `Business date is ${shortDate(h.business_date)}.` })}
          </div>
          <div class="card">
            <div class="card-head"><h2>Recently opened accounts</h2></div>
            ${recents.length ? `<div class="mini-list">${recents.slice(0, 6).map((r) => `
              <div class="mini-row" role="button" tabindex="0" data-open-acct="${esc(r.account_id)}">
                <div class="grow"><div class="t">${esc(r.customer_name || "")}</div><div class="s mono">#${esc(r.number)}</div></div>
                <span class="muted">Open →</span></div>`).join("")}</div>`
              : emptyCta({ icon: "user", title: "No accounts opened yet", text: "Press / or ⌘K to find a customer by name, mobile or account number.", cta: `<button class="btn btn-sm" data-go="support">Find a customer</button>` })}
          </div>
          <div class="card">
            <div class="card-head"><h2>My recent actions</h2><button class="btn btn-quiet btn-sm" id="home-activity">All activity</button></div>
            ${h.activity.length ? `<div class="mini-list">${h.activity.map((ev, i) => `
              <div class="mini-row" role="button" tabindex="0" data-home-op="${i}">
                <div class="grow"><div class="t">${esc(humanize(ev.operation_type))}</div>
                  <div class="s">${ev.account_number ? `#${esc(ev.account_number)} · ` : ""}${esc(ageWords(ev.created_at))}</div></div></div>`).join("")}</div>`
              : `<p class="hint">Your approvals, payments and notes will be listed here.</p>`}
          </div>
        </div>
      </div>`;
  } catch (e) { body.innerHTML = errorCard(e, "home"); }
}

document.addEventListener("click", (e) => {
  const sr = e.target.closest("[data-home-sr]");
  if (sr) { history.pushState(null, "", "#/requests"); setView("requests", { noLoad: true }); loadRequests().then(() => openRequest(sr.dataset.homeSr)); return; }
  const op = e.target.closest("[data-home-op]");
  if (op) { showOperationModal(state.homeData.activity[Number(op.dataset.homeOp)]); return; }
  if (e.target.closest("#home-activity")) openDrawer();
});

/* ---------------- Collections ---------------- */

const COL_CHANNELS = ["CALL", "SMS", "EMAIL", "WHATSAPP", "FIELD_VISIT"];
const COL_OUTCOMES = ["CONNECTED", "NO_ANSWER", "WRONG_NUMBER", "REFUSED", "CALLBACK", "PROMISED", "DISPUTED", "SWITCHED_OFF"];

function ptpBadge(st) {
  if (!st) return `<span class="muted">—</span>`;
  return badge(st, st === "KEPT" ? "ok" : st === "BROKEN" ? "bad" : "warn");
}

renderCollections = async function renderCollectionsWB() {
  const body = $("#collections-body");
  if (!body) return;
  if (state.colAccount) return renderCollectionCase(state.colAccount);
  const scope = state.colScope || "all";
  body.innerHTML = skeleton("kpis") + skeleton("table", 6);
  try {
    const q = new URLSearchParams({ scope });
    if (state.colBucket) q.set("bucket", state.colBucket);
    if (state.colPtp) q.set("ptp", state.colPtp);
    const data = await api(`${CMS}/collections/queue?${q}`);
    const s = data.summary;
    const buckets = Object.keys(s.by_bucket || {});
    body.innerHTML = `
      <div class="kpis">
        <div class="kpi"><span class="l">Delinquent accounts</span><span class="v">${s.accounts}</span><span class="n">${money(s.overdue_paise)} overdue</span></div>
        <button class="kpi ${s.unassigned ? "warn" : ""}" data-col-scope="unassigned"><span class="l">Unassigned</span><span class="v">${s.unassigned}</span><span class="n">No collector owns these</span></button>
        <button class="kpi" data-col-scope="mine"><span class="l">Assigned to me</span><span class="v">${s.mine}</span><span class="n">Your queue</span></button>
        <button class="kpi ${s.actions_due ? "warn" : ""}" data-col-scope="due"><span class="l">Follow-ups due</span><span class="v">${s.actions_due}</span><span class="n">Next action today or earlier</span></button>
        <button class="kpi ${s.ptp?.BROKEN ? "bad" : ""}" data-col-ptp="BROKEN"><span class="l">Broken promises</span><span class="v">${s.ptp?.BROKEN || 0}</span><span class="n">${s.ptp?.OPEN || 0} open · ${s.ptp?.KEPT || 0} kept</span></button>
      </div>
      <div class="card" style="padding:0">
        <div class="toolbar" style="padding:12px 14px 0">
          <div class="tabs" role="tablist" style="margin:0;border:0;padding:0">
            ${[["all", "All"], ["mine", "Mine"], ["unassigned", "Unassigned"], ["due", "Due today"]].map(([k, l]) =>
              `<button class="tab ${scope === k ? "is-active" : ""}" role="tab" aria-selected="${scope === k}" data-col-scope="${k}">${l}</button>`).join("")}
          </div>
          <span class="grow"></span>
          <select id="col-bucket" aria-label="Bucket"><option value="">All buckets</option>
            ${buckets.map((b) => `<option value="${esc(b)}" ${state.colBucket === b ? "selected" : ""}>${esc(humanize(b))} (${s.by_bucket[b].count})</option>`).join("")}</select>
          <select id="col-ptp" aria-label="Promise status"><option value="">Any promise</option>
            ${["OPEN", "KEPT", "BROKEN", "NONE"].map((p) => `<option value="${p}" ${state.colPtp === p ? "selected" : ""}>${p === "NONE" ? "No promise" : humanize(p)}</option>`).join("")}</select>
        </div>
        <div class="table-wrap"><table class="data">
          <thead><tr><th>Account</th><th>Customer</th><th class="num">DPD</th><th>Bucket</th><th class="num">Overdue</th>
            <th class="num">Outstanding</th><th>Owner</th><th>Promise</th><th>Last contact</th><th>Next action</th></tr></thead>
          <tbody>${(data.items || []).map((i) => `
            <tr class="row-link ${i.ptp_status === "BROKEN" || i.action_due ? "row-overdue" : i.assigned_to === currentActor() ? "row-mine" : ""}" tabindex="0" data-col-open="${esc(i.account_id)}">
              <td class="mono strong">#${esc(i.account_number)}</td>
              <td><div class="strong">${esc(i.customer_name)}</div><div class="muted" style="font-size:11px">${esc(i.program_name)}</div></td>
              <td class="num"><span class="dpd ${dpdClass(i.dpd)}">${i.dpd}</span></td>
              <td>${badge(i.bucket, i.dpd >= 60 ? "bad" : "warn")}</td>
              <td class="num strong">${money(i.overdue_paise)}</td>
              <td class="num">${money(i.outstanding_paise)}</td>
              <td>${i.assigned_to ? esc(i.assigned_to) : `<span class="muted">Unassigned</span>`}</td>
              <td>${ptpBadge(i.ptp_status)}${i.ptp?.ptp_date ? `<div class="muted" style="font-size:11px">${shortDate(i.ptp.ptp_date)} · ${money(i.ptp.ptp_amount_paise)}</div>` : ""}</td>
              <td>${i.last_contact ? `${esc(humanize(i.last_contact.outcome || i.last_contact.action_type))}<div class="muted" style="font-size:11px">${esc(ageWords(i.last_contact.acted_at))}</div>` : `<span class="muted">Never</span>`}</td>
              <td>${i.next_action_date ? `<span class="${i.action_due ? "sla BREACHED" : ""}">${shortDate(i.next_action_date)}</span>` : "—"}</td>
            </tr>`).join("") || `<tr><td colspan="10">${emptyCta({ icon: "phone", title: "No accounts in this view", text: scope === "mine" ? "Nothing is assigned to you. Pick up unassigned accounts to start working them." : "Change the filters to see more accounts.", cta: scope !== "all" ? `<button class="btn btn-secondary btn-sm" data-col-scope="all">Show all accounts</button>` : "" })}</td></tr>`}</tbody>
        </table></div>
      </div>`;
  } catch (e) { body.innerHTML = errorCard(e, "collections"); }
};

async function renderCollectionCase(accountId) {
  const body = $("#collections-body");
  body.innerHTML = skeleton("table", 8);
  try {
    const d = await api(`${CMS}/collections/accounts/${accountId}`);
    state.colDetail = d;
    renderCrumbs();
    const dl = d.delinquency || {};
    const can = (f) => canFeature("collections", f);
    const openPtp = (d.actions || []).find((a) => a.action_type === "PTP" && a.ptp?.status === "OPEN");
    const tone = (a) => a.action_type === "WRITE_OFF" ? "bad" : a.action_type === "PTP" ? (a.ptp?.status === "BROKEN" ? "bad" : a.ptp?.status === "KEPT" ? "ok" : "warn") : "";
    body.innerHTML = `
      <div class="ops-bar" style="margin-bottom:12px">
        <button class="btn btn-secondary btn-sm" data-col-back="1">← Back to queue</button>
        <div class="btn-row">
          <button class="btn btn-secondary btn-sm" data-open-acct="${esc(d.account.account_id)}">Open in Account 360</button>
          ${can("log_contact") ? `<button class="btn btn-sm" data-col-act="contact">Log contact</button>` : ""}
          ${can("record_ptp") ? `<button class="btn btn-secondary btn-sm" data-col-act="ptp" ${openPtp ? "disabled title=\"An open promise already exists\"" : ""}>Record promise to pay</button>` : ""}
          ${can("assign_collector") ? `<button class="btn btn-secondary btn-sm" data-col-act="assign">Assign</button>` : ""}
          ${can("log_contact") ? `<button class="btn btn-secondary btn-sm" data-col-act="note">Add note</button>` : ""}
          ${can("offer_ots") ? `<button class="btn btn-secondary btn-sm" data-col-act="ots">Offer settlement</button>` : ""}
          ${can("write_off") ? `<button class="btn btn-danger btn-sm" data-col-act="writeoff">Write off</button>` : ""}
        </div>
      </div>
      <div class="card" style="margin-bottom:16px">
        <div class="acct-head">
          <div><div class="acct-title"><h2>${esc(d.customer.name)}</h2>${badge(dl.bucket || "CURRENT", (dl.dpd || 0) >= 60 ? "bad" : "warn")}</div>
            <div class="acct-meta">#${esc(d.account.number)} · ${esc(d.program?.program_name || "")} · ${esc(d.customer.mobile || "")} · ${esc(d.customer.email || "")}</div></div>
          <div style="text-align:right"><div class="stat-label">Owner</div><div class="strong">${esc(d.assignment?.assigned_to || "Unassigned")}</div>
            <div class="muted" style="font-size:11.5px">${d.assignment?.next_action_date ? `Next action ${shortDate(d.assignment.next_action_date)}` : ""}</div></div>
        </div>
        <div class="kpis" style="margin:14px 0 0">
          <div class="kpi bad"><span class="l">Days past due</span><span class="v">${dl.dpd ?? 0}</span><span class="n">Oldest due ${shortDate((d.bucket_balances || [])[0]?.oldest_due_date)}</span></div>
          <div class="kpi"><span class="l">Overdue</span><span class="v">${money(dl.overdue_amount_paise)}</span><span class="n">Fees ${money(dl.overdue_fee_paise)} · EMI ${money(dl.overdue_emi_principal_paise)}</span></div>
          <div class="kpi"><span class="l">Total outstanding</span><span class="v">${money(d.balance?.total_outstanding_paise)}</span><span class="n">Billed ${money(d.balance?.billed_outstanding_paise)}</span></div>
          <div class="kpi ${openPtp ? "warn" : ""}"><span class="l">Open promise</span><span class="v">${openPtp ? money(openPtp.ptp_amount_paise) : "None"}</span><span class="n">${openPtp ? `by ${shortDate(openPtp.ptp_date)}` : "Record one after a call"}</span></div>
        </div>
      </div>
      <div class="two-col">
        <div class="card">
          <div class="card-head"><h2>Case history</h2><span class="muted mono">${(d.actions || []).length}</span></div>
          ${(d.actions || []).length ? `<div class="timeline">${d.actions.map((a) => `
            <div class="tl-item ${tone(a)}">
              <div class="tl-title">${esc(humanize(a.action_type))}${a.channel ? ` · ${esc(humanize(a.channel))}` : ""}${a.outcome ? ` · ${esc(humanize(a.outcome))}` : ""}
                ${a.action_type === "PTP" ? ` ${ptpBadge(a.ptp?.status)}` : ""}</div>
              ${a.action_type === "PTP" ? `<div>${money(a.ptp_amount_paise)} by ${shortDate(a.ptp_date)}${a.ptp?.paid_since_paise ? ` · paid ${money(a.ptp.paid_since_paise)} since` : ""}</div>` : ""}
              ${a.note ? `<div>${esc(a.note)}</div>` : ""}
              <div class="tl-meta">${esc(a.actor)} · ${shortDateTime(a.acted_at)}${a.next_action_date ? ` · next ${shortDate(a.next_action_date)}` : ""}</div>
            </div>`).join("")}</div>`
            : emptyCta({ icon: "phone", title: "No contact recorded yet", text: "Log the first call or message to start the case.", cta: can("log_contact") ? `<button class="btn btn-sm" data-col-act="contact">Log contact</button>` : "" })}
        </div>
        <div class="grid" style="gap:16px">
          <div class="card"><div class="card-head"><h2>Overdue by component</h2></div>
            ${(d.bucket_balances || []).map((b) => `
              ${[["Principal", b.principal_paise], ["Cash principal", b.cash_principal_paise], ["EMI principal", b.emi_principal_paise], ["EMI interest", b.emi_interest_paise], ["Fees", b.fee_paise], ["Charges", b.charge_paise], ["GST", b.gst_paise]]
                .filter(([, v]) => v).map(([k, v]) => `<div class="list-row"><span class="k">${k}</span><span class="v">${money(v)}</span></div>`).join("")}
              <div class="list-row"><span class="k strong">${esc(humanize(b.bucket))}</span><span class="v strong">${money(b.total_paise)}</span></div>`).join("") || `<p class="hint">No overdue statements.</p>`}
          </div>
          <div class="card"><div class="card-head"><h2>Voice calls</h2><span class="muted mono">${(d.voice_sessions || []).length}</span></div>
            ${(d.voice_sessions || []).length ? `<div class="mini-list">${d.voice_sessions.map((v) => `
              <div class="mini-row" style="cursor:default"><div class="grow"><div class="t">${esc(humanize(v.outcome || v.direction))}${v.escalated ? ` ${badge("ESCALATED", "warn")}` : ""}</div>
                <div class="s">${esc(v.summary || "")}</div></div><span class="muted" style="font-size:11.5px">${esc(ageWords(v.started_at))}</span></div>`).join("")}</div>`
              : `<p class="hint">No calls with this customer.</p>`}
          </div>
          <div class="card"><div class="card-head"><h2>Settlement offers</h2></div>
            ${(d.ots_requests || []).length ? (d.ots_requests || []).map((r) => `<div class="list-row"><span class="k">#${esc(r.number || "")} · ${esc(humanize(r.status))}</span><span class="v">${money(r.parameters?.settlement_amount_paise)}</span></div>`).join("")
              : `<p class="hint">No one-time settlement has been offered.</p>`}
            ${(d.campaign_tasks || []).length ? `<div class="stat-label" style="margin-top:10px">Campaign tasks</div>${d.campaign_tasks.map((t) => `<div class="list-row"><span class="k">${esc(humanize(t.campaign_code || t.campaign_type || "Campaign"))}</span><span class="v">${badge(t.status || t.task_status)}</span></div>`).join("")}` : ""}
          </div>
        </div>
      </div>`;
  } catch (e) { body.innerHTML = errorCard(e, "collections"); }
}

function openCollectionForm(kind) {
  const d = state.colDetail;
  if (!d) return;
  const today = new Date().toISOString().slice(0, 10);
  const plus = (n) => new Date(Date.now() + n * 864e5).toISOString().slice(0, 10);
  const forms = {
    contact: ["Log contact", `
      <div class="field"><label for="cf-ch">Channel</label><select id="cf-ch" name="channel">${COL_CHANNELS.map((c) => `<option value="${c}">${esc(humanize(c))}</option>`).join("")}</select></div>
      <div class="field"><label for="cf-out">Outcome</label><select id="cf-out" name="outcome">${COL_OUTCOMES.map((c) => `<option value="${c}">${esc(humanize(c))}</option>`).join("")}</select></div>
      <div class="field"><label for="cf-next">Next action date</label><input id="cf-next" name="next_action_date" type="date" min="${today}" value="${plus(2)}" /></div>
      <div class="field full"><label for="cf-note">Note</label><textarea id="cf-note" name="note" rows="3" placeholder="What was said, what was agreed"></textarea></div>`, "Save contact"],
    ptp: ["Record promise to pay", `
      <p class="hint full">Outstanding ${money(d.balance?.total_outstanding_paise)} · overdue ${money(d.delinquency?.overdue_amount_paise)}. Only one open promise is allowed at a time.</p>
      <div class="field"><label for="cf-pd">Promised date</label><input id="cf-pd" name="ptp_date" type="date" min="${today}" value="${plus(5)}" required /></div>
      <div class="field"><label for="cf-pa">Amount (INR)</label><input id="cf-pa" name="amount" type="number" step="0.01" min="1" value="${inrInput(d.delinquency?.overdue_amount_paise)}" required /></div>
      <div class="field"><label for="cf-pch">Channel</label><select id="cf-pch" name="channel">${COL_CHANNELS.map((c) => `<option value="${c}">${esc(humanize(c))}</option>`).join("")}</select></div>
      <div class="field full"><label for="cf-pn">Note</label><input id="cf-pn" name="note" placeholder="e.g. after salary credit" /></div>`, "Record promise"],
    assign: ["Assign collector", `
      <div class="field"><label for="cf-as">Collector</label><select id="cf-as" name="assigned_to">${Array.from($("#operator-select").options).map((o) => `<option value="${esc(o.value)}" ${o.value === d.assignment?.assigned_to ? "selected" : ""}>${esc(o.value)}</option>`).join("")}</select></div>
      <div class="field"><label for="cf-q">Queue</label><input id="cf-q" name="queue" value="${esc(d.assignment?.queue || d.delinquency?.bucket || "")}" /></div>
      <div class="field full"><label for="cf-an">Note</label><input id="cf-an" name="note" placeholder="Why this collector" /></div>`, "Assign"],
    note: ["Add note", `<div class="field full"><label for="cf-nn">Note</label><textarea id="cf-nn" name="note" rows="4" required></textarea></div>`, "Save note"],
    ots: ["Offer one-time settlement", `
      <p class="hint full">Creates an OTS service request for approval. Outstanding ${money(d.balance?.total_outstanding_paise)}.</p>
      <div class="field"><label for="cf-sa">Settlement amount (INR)</label><input id="cf-sa" name="amount" type="number" step="0.01" min="1" required value="${inrInput(Math.round((d.balance?.total_outstanding_paise || 0) * 0.7))}" /></div>
      <div class="field"><label for="cf-sd">Pay by</label><input id="cf-sd" name="payment_due_date" type="date" min="${today}" value="${plus(15)}" required /></div>
      <div class="field full"><label for="cf-sr">Reason</label><input id="cf-sr" name="reason" required placeholder="Hardship: job loss" /></div>`, "Send for approval"],
    writeoff: ["Write off account", `
      <p class="hint full" style="color:var(--red)">Writes off ${money(d.balance?.total_outstanding_paise)}. This moves the account to WRITE_OFF and cannot be undone here.</p>
      <div class="field full"><label for="cf-wr">Reason</label><input id="cf-wr" name="reason" required placeholder="180+ DPD, no recovery prospect" /></div>`, "Write off"],
  };
  const [title, fields, label] = forms[kind];
  showHtmlModal(title, `<form data-form="x-col-${kind}" class="form-grid">${fields}
    <div class="full"><button class="btn ${kind === "writeoff" ? "btn-danger" : ""}" type="submit">${label}</button></div></form>`);
}

document.addEventListener("click", (e) => {
  const sc = e.target.closest("[data-col-scope]");
  if (sc) { state.colScope = sc.dataset.colScope; state.colPtp = ""; renderCollections(); return; }
  const pt = e.target.closest("[data-col-ptp]");
  if (pt) { state.colScope = "all"; state.colPtp = pt.dataset.colPtp; renderCollections(); return; }
  const op = e.target.closest("[data-col-open]");
  if (op) { state.colAccount = op.dataset.colOpen; history.pushState(null, "", `#/collections/${state.colAccount}`); renderCollections(); return; }
  if (e.target.closest("[data-col-back]")) { state.colAccount = null; state.colDetail = null; history.pushState(null, "", "#/collections"); renderCollections(); renderCrumbs(); return; }
  const act = e.target.closest("[data-col-act]");
  if (act) openCollectionForm(act.dataset.colAct);
});
document.addEventListener("change", (e) => {
  if (e.target.id === "col-bucket") { state.colBucket = e.target.value; renderCollections(); }
  if (e.target.id === "col-ptp") { state.colPtp = e.target.value; renderCollections(); }
});

/* ---------------- Disputes ---------------- */

const DISPUTE_STAGES = ["CHARGEBACK", "REPRESENTMENT", "PRE_ARBITRATION", "ARBITRATION"];

function stageTrack(stage) {
  const i = DISPUTE_STAGES.indexOf(stage);
  return `<div class="stage-track" title="${esc(humanize(stage))}" aria-label="Stage ${i + 1} of 4">${DISPUTE_STAGES.map((_, k) => `<span class="${k <= i ? "on" : ""}"></span>`).join("")}</div>`;
}

async function renderDisputes() {
  const body = $("#disputes-body");
  if (!body) return;
  if (state.disputeId) return renderDisputeDetail(state.disputeId);
  body.innerHTML = skeleton("kpis") + skeleton("table", 5);
  try {
    const q = new URLSearchParams();
    const st = state.disputeStatus ?? "OPEN";
    if (st) q.set("status", st);
    if (state.disputeStage) q.set("stage", state.disputeStage);
    const data = await api(`${CMS}/disputes?${q}`);
    const s = data.summary;
    body.innerHTML = `
      <div class="kpis">
        <div class="kpi"><span class="l">Open disputes</span><span class="v">${s.open}</span><span class="n">${money(s.open_amount_paise)} disputed</span></div>
        <div class="kpi"><span class="l">Provisional credit out</span><span class="v">${money(s.provisional_credit_paise)}</span><span class="n">Given while under review</span></div>
        <div class="kpi ok"><span class="l">Resolved</span><span class="v">${s.resolved}</span><span class="n">All time</span></div>
        ${DISPUTE_STAGES.map((k) => `<button class="kpi" data-dispute-stage="${k}"><span class="l">${esc(humanize(k))}</span><span class="v">${s.by_stage?.[k] || 0}</span><span class="n">open at this stage</span></button>`).join("")}
      </div>
      <div class="card" style="padding:0">
        <div class="toolbar" style="padding:12px 14px 0">
          <div class="tabs" style="margin:0;border:0;padding:0">
            ${[["OPEN", "Open"], ["RESOLVED", "Resolved"], ["", "All"]].map(([k, l]) => `<button class="tab ${st === k ? "is-active" : ""}" data-dispute-status="${k}">${l}</button>`).join("")}
          </div>
          ${state.disputeStage ? `<span class="chip">${esc(humanize(state.disputeStage))}<button aria-label="Clear stage filter" data-dispute-stage="">×</button></span>` : ""}
        </div>
        <div class="table-wrap"><table class="data">
          <thead><tr><th>Dispute</th><th>Customer</th><th>Transaction</th><th class="num">Amount</th><th>Stage</th><th>Status</th><th class="num">Provisional</th><th>Opened</th></tr></thead>
          <tbody>${(data.items || []).map((d) => `
            <tr class="row-link ${d.age_days > 30 && d.status === "OPEN" ? "row-overdue" : ""}" tabindex="0" data-dispute-open="${esc(d.dispute_id)}">
              <td class="mono strong">#${esc(d.dispute_number || d.dispute_id.slice(0, 10))}</td>
              <td><div class="strong">${esc(d.customer_name || "—")}</div><div class="muted mono" style="font-size:11px">#${esc(d.account_number || "")}</div></td>
              <td>${esc(d.merchant_name || d.narrative || "—")}<div class="muted" style="font-size:11px">${esc(d.reason || "")}</div></td>
              <td class="num strong">${money(d.amount_paise)}</td>
              <td style="min-width:130px">${esc(humanize(d.stage))}${stageTrack(d.stage)}</td>
              <td>${badge(d.status)}</td>
              <td class="num">${d.provisional_credit_paise ? money(d.provisional_credit_paise) : "—"}</td>
              <td class="muted">${shortDate(d.opened_at || d.created_at)}${d.age_days != null ? `<div style="font-size:11px">${d.age_days}d old</div>` : ""}</td>
            </tr>`).join("") || `<tr><td colspan="8">${emptyCta({ icon: "scale", title: st === "OPEN" ? "No open disputes" : "No disputes match", text: "A dispute starts when a chargeback request is approved. Raise one from a transaction in Account 360.", cta: `<button class="btn btn-secondary btn-sm" data-go="support">Open Account 360</button>` })}</td></tr>`}</tbody>
        </table></div>
      </div>`;
  } catch (e) { body.innerHTML = errorCard(e, "disputes"); }
}

function disputeFormCard(data, open) {
  const f = data.form;
  const task = (data.outbound_tasks || [])[0];
  if (f) {
    return `<div class="card" style="margin-bottom:16px"><div class="card-head"><div><h2>Dispute form</h2>
      <p class="hint">Submitted ${shortDateTime(f.submitted_at)} by ${esc(f.submitted_by)} via ${esc(humanize(f.submitted_via))}${f.voice_session_id ? ` · <button class="btn btn-quiet btn-sm" data-call-session="${esc(f.voice_session_id)}">Call transcript</button>` : ""}</p></div>${badge("SUBMITTED", "ok")}</div>
      <div class="grid grid-3" style="gap:0 16px">
        <div class="list-row"><span class="k">Reason</span><span class="v strong">${esc(humanize(f.reason_code))}</span></div>
        <div class="list-row"><span class="k">Card with customer</span><span class="v">${f.card_in_possession == null ? "—" : f.card_in_possession ? "Yes" : "No"}</span></div>
        <div class="list-row"><span class="k">Merchant contacted</span><span class="v">${f.merchant_contacted == null ? "—" : f.merchant_contacted ? `Yes${f.merchant_contact_date ? `, ${shortDate(f.merchant_contact_date)}` : ""}` : "No"}</span></div>
      </div>
      <p style="margin:10px 0 0">${esc(f.description)}</p></div>`;
  }
  if (!open) return "";
  return `<div class="card" style="margin-bottom:16px"><div class="card-head"><div><h2>Dispute form</h2>
    <p class="hint">${task ? `Outbound call ${esc(humanize(task.status).toLowerCase())}${task.attempts ? ` · ${task.attempts} attempt(s)` : ""}.` : "No form call queued for this program."}</p></div>${badge("PENDING", "warn")}</div>
    <div class="btn-row">${task && ["QUEUED", "IN_PROGRESS", "NO_ANSWER"].includes(task.status) ? `<button class="btn btn-sm" data-call-outbound-task="${esc(task.task_id)}">Call customer now</button>` : ""}
      <button class="btn btn-secondary btn-sm" data-outbound-form="${esc(data.dispute.dispute_id)}">Fill form manually</button></div></div>`;
}

async function renderDisputeDetail(id) {
  const body = $("#disputes-body");
  body.innerHTML = skeleton("table", 8);
  try {
    const data = await api(`${CMS}/disputes/${id}`);
    state.disputeDetail = data;
    renderCrumbs();
    const d = data.dispute;
    const open = d.status === "OPEN";
    const can = canFeature("disputes", "manage_disputes") || canFeature("operations", "manage_chargebacks");
    const nextStage = DISPUTE_STAGES[DISPUTE_STAGES.indexOf(d.stage) + 1];
    body.innerHTML = `
      <div class="ops-bar" style="margin-bottom:12px">
        <button class="btn btn-secondary btn-sm" data-dispute-back="1">← Back to disputes</button>
        ${open && can ? `<div class="btn-row">
          ${nextStage ? `<button class="btn btn-secondary btn-sm" data-dispute-do="advance">Move to ${esc(humanize(nextStage))}</button>` : ""}
          ${!d.provisional_credit_paise ? `<button class="btn btn-secondary btn-sm" data-dispute-do="pc">Give provisional credit</button>` : ""}
          <button class="btn btn-sm" data-dispute-do="merchant">Resolve: merchant liable</button>
          <button class="btn btn-danger btn-sm" data-dispute-do="customer">Resolve: customer liable</button>
        </div>` : ""}
      </div>
      <div class="card" style="margin-bottom:16px">
        <div class="acct-head">
          <div><div class="acct-title"><h2>Dispute #${esc(d.dispute_number || "")}</h2>${badge(d.status)} ${badge(d.stage, "brand")}</div>
            <div class="acct-meta">${esc(d.customer_name || "")} · <a href="#/support/${esc(d.account_id)}" data-open-acct="${esc(d.account_id)}">#${esc(d.account_number || d.account_id)}</a></div></div>
          <div style="min-width:220px">${stageTrack(d.stage)}<div class="muted" style="font-size:11.5px;margin-top:4px">Stage ${DISPUTE_STAGES.indexOf(d.stage) + 1} of 4</div></div>
        </div>
        <div class="kpis" style="margin:14px 0 0">
          <div class="kpi"><span class="l">Disputed</span><span class="v">${money(d.amount_paise)}</span><span class="n">${esc(d.merchant_name || d.narrative || "")}</span></div>
          <div class="kpi"><span class="l">Provisional credit</span><span class="v">${money(d.provisional_credit_paise || 0)}</span><span class="n">${d.provisional_credit_paise ? "Reversed if customer liable" : "Not given"}</span></div>
          <div class="kpi"><span class="l">Opened</span><span class="v" style="font-size:18px">${shortDate(d.opened_at || d.created_at)}</span><span class="n">${d.age_days != null ? `${d.age_days} days ago` : ""}</span></div>
          <div class="kpi"><span class="l">Outcome</span><span class="v" style="font-size:18px">${esc(humanize(open ? "Pending" : (d.resolution_reason ? "Resolved" : d.status)))}</span><span class="n">${esc(d.reason || "")}</span></div>
        </div>
      </div>
      ${disputeFormCard(data, open)}
      <div class="two-col">
        <div class="card"><div class="card-head"><h2>Timeline</h2></div>
          ${(data.timeline || []).length ? `<div class="timeline">${data.timeline.map((t) => `
            <div class="tl-item ${/RESOLVE/.test(t.operation_type) ? "ok" : ""}">
              <div class="tl-title">${esc(humanize(t.operation_type))}</div>
              <div class="tl-meta">${esc(t.actor || "system")} · ${shortDateTime(t.created_at)}</div></div>`).join("")}</div>`
            : `<p class="hint">No recorded operations yet.</p>`}
        </div>
        <div class="card"><div class="card-head"><h2>Linked requests</h2></div>
          ${(data.service_requests || []).length ? `<div class="mini-list">${data.service_requests.map((r) => `
            <div class="mini-row" role="button" tabindex="0" data-home-sr="${esc(r.service_request_id)}"><div class="grow"><div class="t">${esc(shortRequestType(r.type))} #${esc(r.number)}</div>
              <div class="s">${esc(humanize(r.status))}</div></div></div>`).join("")}</div>` : `<p class="hint">No linked service requests.</p>`}
        </div>
      </div>`;
  } catch (e) { body.innerHTML = errorCard(e, "disputes"); }
}

document.addEventListener("click", async (e) => {
  const st = e.target.closest("[data-dispute-status]");
  if (st) { state.disputeStatus = st.dataset.disputeStatus; renderDisputes(); return; }
  const sg = e.target.closest("[data-dispute-stage]");
  if (sg) { state.disputeStage = sg.dataset.disputeStage; state.disputeStatus = "OPEN"; renderDisputes(); return; }
  const op = e.target.closest("[data-dispute-open]");
  if (op) { state.disputeId = op.dataset.disputeOpen; history.pushState(null, "", `#/disputes/${state.disputeId}`); renderDisputes(); return; }
  if (e.target.closest("[data-dispute-back]")) { state.disputeId = null; state.disputeDetail = null; history.pushState(null, "", "#/disputes"); renderDisputes(); renderCrumbs(); return; }
  const act = e.target.closest("[data-dispute-do]");
  if (!act) return;
  const d = state.disputeDetail?.dispute;
  if (!d) return;
  const kind = act.dataset.disputeDo;
  try {
    if (kind === "advance") {
      const { confirmed } = await confirmDialog({ title: "Move to next stage", message: `Move dispute #${d.dispute_number} from ${humanize(d.stage)} to the next stage?`, confirmLabel: "Move stage" });
      if (!confirmed) return;
      await api(`${CMS}/disputes/${d.dispute_id}/advance`, { method: "POST", body: {} });
      toast("Dispute moved to the next stage.", "ok");
    } else if (kind === "pc") {
      const { confirmed } = await confirmDialog({ title: "Give provisional credit", message: `Credit ${money(d.amount_paise)} to the customer while the dispute is reviewed. It is reversed if the customer is found liable.`, confirmLabel: "Give credit" });
      if (!confirmed) return;
      await api(`${CMS}/disputes/${d.dispute_id}/provisional-credit`, { method: "POST", body: {} });
      toast("Provisional credit given.", "ok");
    } else {
      const merchant = kind === "merchant";
      const { confirmed, remarks } = await confirmDialog({
        title: merchant ? "Resolve: merchant liable" : "Resolve: customer liable",
        message: merchant ? `The customer keeps ${money(d.amount_paise)}; the merchant bears the loss.` : "The customer owes the amount. Any provisional credit is reversed.",
        confirmLabel: "Resolve dispute", danger: !merchant, requireRemarks: true,
        defaultRemarks: merchant ? "Merchant failed to represent" : "Representment accepted",
      });
      if (!confirmed) return;
      await api(`${CMS}/disputes/${d.dispute_id}/resolve`, { method: "POST", body: { merchant_liable: merchant, reason: remarks } });
      toast("Dispute resolved.", "ok");
    }
    renderDisputeDetail(d.dispute_id);
  } catch (err) { toast(`${err.code}: ${err.message}`, "error"); }
});

/* ---------------- Audit Trail ---------------- */

async function renderAudit() {
  const body = $("#audit-body");
  if (!body) return;
  const f = state.auditFilters || (state.auditFilters = {});
  if (!state.auditSummary) body.innerHTML = skeleton("kpis") + skeleton("table", 8);
  try {
    const q = new URLSearchParams({ limit: "300" });
    for (const k of ["actor", "group", "operation_type", "date_from", "date_to", "q"]) if (f[k]) q.set(k, f[k]);
    const [data, summary] = await Promise.all([api(`${CMS}/audit/events?${q}`), api(`${CMS}/audit/summary`)]);
    state.auditEvents = data.items || [];
    state.auditSummary = summary;
    const groups = Object.keys(summary.by_group || {});
    const chips = Object.entries(f).filter(([, v]) => v).map(([k, v]) =>
      `<span class="chip">${esc(humanize(k))}: ${esc(v)}<button aria-label="Remove ${esc(k)} filter" data-audit-clear="${esc(k)}">×</button></span>`).join("");
    body.innerHTML = `
      <div class="kpis">
        <div class="kpi"><span class="l">Recorded operations</span><span class="v">${summary.total}</span><span class="n">${summary.last_24h} in the last 24 hours</span>
          ${sparkline((summary.series || []).map((x) => x.count))}</div>
        ${groups.slice(0, 5).map((g) => `<button class="kpi" data-audit-set='{"group":"${esc(g)}"}'><span class="l">${esc(g)}</span><span class="v">${summary.by_group[g]}</span><span class="n">operations</span></button>`).join("")}
      </div>
      <div class="card" style="padding:0">
        <form data-form="x-audit-filter" class="toolbar" style="padding:12px 14px 0">
          <input class="grow" name="q" value="${esc(f.q || "")}" placeholder="Search type, actor, account, input…" aria-label="Search" />
          <select name="group" aria-label="Group"><option value="">All groups</option>${groups.map((g) => `<option ${f.group === g ? "selected" : ""}>${esc(g)}</option>`).join("")}</select>
          <select name="actor" aria-label="Actor"><option value="">All actors</option>${(summary.actors || []).map((a) => `<option ${f.actor === a ? "selected" : ""}>${esc(a)}</option>`).join("")}</select>
          <select name="operation_type" aria-label="Operation type"><option value="">All types</option>${(summary.types || []).map((t) => `<option value="${esc(t)}" ${f.operation_type === t ? "selected" : ""}>${esc(humanize(t))}</option>`).join("")}</select>
          <input type="date" name="date_from" value="${esc(f.date_from || "")}" aria-label="From date" />
          <input type="date" name="date_to" value="${esc(f.date_to || "")}" aria-label="To date" />
          <button class="btn btn-sm" type="submit">Apply</button>
          <button class="btn btn-secondary btn-sm" type="button" data-audit-export="1">Export CSV</button>
        </form>
        ${chips ? `<div class="chips" style="padding:8px 14px 0">${chips}<button class="btn btn-quiet btn-sm" data-audit-clear="*">Clear all</button></div>` : ""}
        <div class="table-wrap" style="margin-top:8px"><table class="data">
          <thead><tr><th>When</th><th>Actor</th><th>Operation</th><th>Group</th><th>Account</th><th>Key input</th><th>Status</th></tr></thead>
          <tbody>${state.auditEvents.map((ev, i) => {
            const p = ev.payload || {};
            const keyInput = Object.entries(p).filter(([k]) => k !== "account_id").slice(0, 3)
              .map(([k, v]) => `${k}=${typeof v === "object" ? JSON.stringify(v) : v}`).join(" · ");
            return `<tr class="row-link" tabindex="0" data-audit-idx="${i}">
              <td class="muted" style="white-space:nowrap">${shortDateTime(ev.created_at)}</td>
              <td class="mono">${esc(ev.actor)}</td>
              <td class="strong">${esc(humanize(ev.operation_type))}</td>
              <td>${badge(ev.group, "plain")}</td>
              <td>${ev.account_number ? `<span class="mono">#${esc(ev.account_number)}</span><div class="muted" style="font-size:11px">${esc(ev.customer_name || "")}</div>` : "—"}</td>
              <td class="mono muted" style="max-width:320px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${esc(keyInput)}">${esc(keyInput || "—")}</td>
              <td>${badge(ev.status)}</td></tr>`;
          }).join("") || `<tr><td colspan="7">${emptyCta({ icon: "list", title: "No operations match", text: "Every approval, payment, block, note and configuration change is recorded here as it happens." })}</td></tr>`}</tbody>
        </table></div>
      </div>`;
  } catch (e) { body.innerHTML = errorCard(e, "audit"); }
}

function downloadCsv(filename, header, rows) {
  const escCsv = (v) => { const s = v == null ? "" : String(v); return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s; };
  const csv = [header, ...rows].map((r) => r.map(escCsv).join(",")).join("\n");
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([csv], { type: "text/csv" }));
  a.download = filename;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 2000);
}

document.addEventListener("click", (e) => {
  const set = e.target.closest("[data-audit-set]");
  if (set) { state.auditFilters = { ...(state.auditFilters || {}), ...JSON.parse(set.dataset.auditSet) }; renderAudit(); return; }
  const clr = e.target.closest("[data-audit-clear]");
  if (clr) { if (clr.dataset.auditClear === "*") state.auditFilters = {}; else delete state.auditFilters[clr.dataset.auditClear]; renderAudit(); return; }
  if (e.target.closest("[data-audit-export]")) {
    downloadCsv(`audit-${new Date().toISOString().slice(0, 10)}.csv`,
      ["created_at", "actor", "operation_type", "group", "account_number", "operation_id", "status", "payload"],
      (state.auditEvents || []).map((ev) => [ev.created_at, ev.actor, ev.operation_type, ev.group, ev.account_number, ev.operation_id, ev.status, JSON.stringify(ev.payload || {})]));
  }
});

/* ---------------- Statement E-mails ---------------- */

async function renderComms() {
  const body = $("#comms-body");
  if (!body) return;
  body.innerHTML = skeleton("kpis") + skeleton("table", 6);
  try {
    const q = new URLSearchParams();
    if (state.commStatus) q.set("status", state.commStatus);
    if (state.commQ) q.set("q", state.commQ);
    const data = await api(`${CMS}/communications?${q}`);
    const by = data.by_status || {};
    const smtp = data.smtp || {};
    const canResend = canFeature("comms", "resend_statement");
    const tone = (s) => s === "BOUNCED" ? "bad" : s === "OPENED" || s === "DELIVERED" ? "ok" : "warn";
    body.innerHTML = `
      <div class="card" style="margin-bottom:12px;padding:10px 14px;display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap">
        <div style="display:flex;align-items:center;gap:10px">
          ${badge(smtp.configured ? "SMTP CONNECTED" : "PREVIEW MODE", smtp.configured ? "ok" : "info")}
          <span class="muted" style="font-size:12.5px">
            ${smtp.configured
              ? `Sending branded HTML + PDF statements via <strong class="mono">${esc(smtp.host)}:${esc(String(smtp.port || 587))}</strong> from <strong class="mono">${esc(smtp.from_email)}</strong>${smtp.override_to ? ` (override → <strong class="mono">${esc(smtp.override_to)}</strong>)` : ""}`
              : `Branded HTML + PDF statements are generated &amp; previewable. Set <span class="mono">SMTP_HOST</span>, <span class="mono">SMTP_USERNAME</span>, <span class="mono">SMTP_PASSWORD</span> in <span class="mono">.env</span> to send real e-mails.`}
          </span>
        </div>
      </div>
      <div class="kpis">
        ${["", "DELIVERED", "OPENED", "BOUNCED"].map((k) => `<button class="kpi ${k === "BOUNCED" && by.BOUNCED ? "bad" : ""}" data-comm-status="${k}" aria-pressed="${(state.commStatus || "") === k}">
          <span class="l">${k ? esc(humanize(k)) : "All statement e-mails"}</span>
          <span class="v">${k ? by[k] || 0 : Object.values(by).reduce((a, b) => a + b, 0)}</span>
          <span class="n">${k === "BOUNCED" ? "Fix the e-mail, then re-send" : k === "OPENED" ? "Customer opened it" : k === "DELIVERED" ? "Reached the inbox" : "Sent on statement runs and re-sends"}</span></button>`).join("")}
      </div>
      <div class="card" style="padding:0">
        <form data-form="x-comm-filter" class="toolbar" style="padding:12px 14px 0">
          <input class="grow" name="q" value="${esc(state.commQ || "")}" placeholder="Search recipient, customer, subject…" aria-label="Search" />
          ${state.commStatus ? `<span class="chip">${esc(humanize(state.commStatus))}<button aria-label="Clear status filter" data-comm-status="">×</button></span>` : ""}
          <button class="btn btn-sm" type="submit">Search</button>
        </form>
        <div class="table-wrap" style="margin-top:8px"><table class="data">
          <thead><tr><th>Sent</th><th>Account</th><th>Recipient</th><th>Statement</th><th>Trigger</th><th>Status</th><th></th></tr></thead>
          <tbody>${(data.items || []).map((c) => `
            <tr class="${c.delivery_status === "BOUNCED" ? "row-overdue" : ""}">
              <td class="muted" style="white-space:nowrap">${shortDateTime(c.sent_at || c.created_at)}</td>
              <td><a href="#/support/${esc(c.account_id)}" data-open-acct="${esc(c.account_id)}" class="mono">#${esc(c.account_number || "")}</a></td>
              <td class="mono">${esc(c.recipient || "—")}</td>
              <td>${esc(c.subject || "")}<div class="muted" style="font-size:11px">${esc(c.attachment || "")}</div></td>
              <td>${esc(humanize(c.trigger))}<div class="muted" style="font-size:11px">${esc(c.triggered_by || "")}</div></td>
              <td>${badge(c.delivery_status, tone(c.delivery_status))}${c.failure_reason ? `<div class="muted" style="font-size:11px">${esc(c.failure_reason)}</div>` : ""}</td>
              <td><div class="row-actions">
                ${c.email_preview_url ? `<a class="btn btn-secondary btn-sm" href="${esc(c.email_preview_url)}" target="_blank" rel="noreferrer">Preview HTML</a>` : ""}
                ${c.statement_pdf_url ? `<a class="btn btn-secondary btn-sm" href="${esc(c.statement_pdf_url)}" target="_blank" rel="noreferrer">PDF</a>` : ""}
                ${canResend ? `<button class="btn btn-secondary btn-sm" data-resend-bill="${esc(c.bill_id)}">Re-send</button>` : ""}</div></td>
            </tr>`).join("") || `<tr><td colspan="7">${emptyCta({ icon: "mail", title: "No statement e-mails", text: "A statement is e-mailed to the customer every time a statement is generated." })}</td></tr>`}</tbody>
        </table></div>
      </div>`;
  } catch (e) { body.innerHTML = errorCard(e, "comms"); }
}

async function resendStatement(billId, after) {
  const { confirmed } = await confirmDialog({ title: "Re-send statement", message: "E-mail this statement again to the customer's registered address?", confirmLabel: "Re-send" });
  if (!confirmed) return;
  try {
    const out = await api(`${CMS}/bills/${billId}/email`, { method: "POST", body: {} });
    const c = out.communication || out;
    toast(c.delivery_status === "BOUNCED" ? `Bounced: ${c.failure_reason || "no e-mail on file"}` : `Statement e-mailed to ${c.recipient}.`, c.delivery_status === "BOUNCED" ? "error" : "ok");
    after?.();
  } catch (err) { toast(`${err.code}: ${err.message}`, "error"); }
}

document.addEventListener("click", (e) => {
  const st = e.target.closest("[data-comm-status]");
  if (st) { state.commStatus = st.dataset.commStatus; renderComms(); return; }
  const rs = e.target.closest("[data-resend-bill]");
  if (rs) resendStatement(rs.dataset.resendBill, () => (state.view === "comms" ? renderComms() : renderAccountPanel()));
});

/* ---------------- x- forms ---------------- */

document.addEventListener("submit", async (e) => {
  const form = e.target.closest("form[data-form^='x-']");
  if (!form) return;
  e.preventDefault();
  const kind = form.dataset.form;
  const data = Object.fromEntries(new FormData(form).entries());
  const acc = state.colDetail?.account?.account_id;
  try {
    if (kind === "x-audit-filter") {
      state.auditFilters = Object.fromEntries(Object.entries(data).filter(([, v]) => v));
      return renderAudit();
    }
    if (kind === "x-comm-filter") { state.commQ = data.q; return renderComms(); }
    if (kind === "x-col-contact") {
      await api(`${CMS}/collections/accounts/${acc}/contacts`, { method: "POST", body: { channel: data.channel, outcome: data.outcome, note: data.note || null, next_action_date: data.next_action_date || null } });
      toast("Contact logged.", "ok");
    } else if (kind === "x-col-ptp") {
      await api(`${CMS}/collections/accounts/${acc}/ptp`, { method: "POST", body: { ptp_date: data.ptp_date, amount_paise: rupeesToPaise(data.amount), note: data.note || null, channel: data.channel } });
      toast("Promise to pay recorded.", "ok");
    } else if (kind === "x-col-assign") {
      await api(`${CMS}/collections/accounts/${acc}/assign`, { method: "POST", body: { assigned_to: data.assigned_to, queue: data.queue || null, note: data.note || null } });
      toast(`Assigned to ${data.assigned_to}.`, "ok");
    } else if (kind === "x-col-note") {
      await api(`${CMS}/collections/accounts/${acc}/notes`, { method: "POST", body: { note: data.note } });
      toast("Note added.", "ok");
    } else if (kind === "x-col-ots") {
      const out = await api(`${CMS}/collections/accounts/${acc}/ots`, { method: "POST", body: { settlement_amount_paise: rupeesToPaise(data.amount), payment_due_date: data.payment_due_date, reason: data.reason } });
      toast(`Settlement offer sent for approval${out.request?.number ? ` (#${out.request.number})` : ""}.`, "ok");
    } else if (kind === "x-col-writeoff") {
      const { confirmed } = await confirmDialog({ title: "Confirm write-off", message: "Write off this account? This cannot be undone here.", confirmLabel: "Write off", danger: true });
      if (!confirmed) return;
      await api(`${CMS}/collections/accounts/${acc}/write-off`, { method: "POST", body: { reason: data.reason } });
      toast("Account written off.", "ok");
    } else if (window.handleEnhanceForm) {
      return await window.handleEnhanceForm(kind, data, form);
    }
    closeModal();
    if (kind.startsWith("x-col-")) renderCollectionCase(acc);
  } catch (err) { toast(`${err.code || "ERROR"}: ${err.message}`, "error"); }
});

/* ---------------- first boot of a fresh deployment ----------------
   A new deployment seeds its demo data in the background for about a minute (catalog, roles,
   books, then Collections and Offers agents and campaigns). A console opened during that minute
   would keep the empty permissions it loaded first, so it shows a notice, waits for the seed to
   finish, then reloads the actor's access and the current screen. */
(async function watchFirstBoot() {
  const read = () => fetch("/health").then((r) => r.json()).then((h) => h.bootstrap?.status).catch(() => null);
  if ((await read()) !== "in_progress") return;
  const note = document.createElement("div");
  note.className = "cv-banner warn boot-note";
  note.setAttribute("role", "status");
  note.textContent = "Setting up the demo data for this new deployment. This takes about a minute; the console refreshes itself when it is ready.";
  document.querySelector("main")?.prepend(note);
  for (;;) {
    await new Promise((r) => setTimeout(r, 3000));
    const s = await read();
    if (s === "in_progress") continue;
    note.remove();
    await loadActorAccess();
    setView(state.view);
    if (s === "complete") toast("Demo data is ready.", "ok");
    else toast("Demo data setup did not finish. Check the server log.", "error");
    return;
  }
})();
