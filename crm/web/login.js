/* Unhold Operations Console — Authentication Gate & Persona Directory.
   Loaded after enhance.js so it can cleanly sync with #operator-select and loadActorAccess(). */

(function initConsoleAuth() {
  const SESSION_KEY = "unhold.console.session";
  const AUTH_API = "/api/cms/v1/admin/auth";

  const ROLE_GROUPS = {
    all: () => true,
    admin: (u) => ["ADMIN", "APPROVER"].includes(u.role_code),
    support: (u) => ["AGENT", "RISK_LEAD"].includes(u.role_code),
    collections: (u) => ["COLLECTIONS", "COLLECTIONS_AGENT"].includes(u.role_code),
    growth: (u) => ["OFFERS_MGR", "VOICE_OPS"].includes(u.role_code),
    product: (u) => ["PRODUCT_MAKER", "PRODUCT_CHECKER", "COMPLIANCE_AUDITOR"].includes(u.role_code),
  };

  let directory = [];
  let activeFilter = "all";
  let searchQuery = "";

  function initials(name) {
    const parts = String(name || "U").trim().split(/\s+/);
    return ((parts[0]?.[0] || "") + (parts[1]?.[0] || parts[0]?.[1] || "")).toUpperCase() || "U";
  }

  function readSession() {
    try {
      const raw = localStorage.getItem(SESSION_KEY);
      if (!raw) return null;
      const parsed = JSON.parse(raw);
      if (!parsed?.token || !parsed?.user?.user_code) return null;
      if (parsed.expires_at && parsed.expires_at * 1000 < Date.now()) {
        localStorage.removeItem(SESSION_KEY);
        return null;
      }
      return parsed;
    } catch {
      return null;
    }
  }

  function saveSession(data) {
    try { localStorage.setItem(SESSION_KEY, JSON.stringify(data)); } catch { /* ignore */ }
    window.__UNHOLD_SESSION__ = data;
  }

  function clearSession() {
    try { localStorage.removeItem(SESSION_KEY); } catch { /* ignore */ }
    window.__UNHOLD_SESSION__ = null;
  }

  function ensureOperatorOption(user) {
    const sel = document.getElementById("operator-select");
    if (!sel || !user?.user_code) return;
    let opt = Array.from(sel.options).find((o) => o.value === user.user_code);
    if (!opt) {
      opt = document.createElement("option");
      opt.value = user.user_code;
      opt.textContent = `${user.full_name} (${user.user_code})`;
      sel.appendChild(opt);
    }
    sel.value = user.user_code;
  }

  function populateOperatorSelect(items) {
    const sel = document.getElementById("operator-select");
    if (!sel || !items?.length) return;
    const prev = sel.value;
    sel.innerHTML = items.map((u) =>
      `<option value="${esc(u.user_code)}">${esc(u.full_name)} · ${esc(u.role_name)}</option>`
    ).join("");
    if (prev && Array.from(sel.options).some((o) => o.value === prev)) sel.value = prev;
  }

  function updateSessionPill(user) {
    const pill = document.getElementById("console-session-pill");
    if (!pill) return;
    if (!user) {
      pill.hidden = true;
      return;
    }
    pill.hidden = false;
    const av = pill.querySelector(".session-avatar");
    const nm = pill.querySelector(".session-name");
    const rl = pill.querySelector(".session-role");
    if (av) av.textContent = initials(user.full_name || user.user_code);
    if (nm) nm.textContent = user.full_name || user.user_code;
    if (rl) rl.textContent = user.role_name || user.role_code || "Operator";
    pill.title = `${user.full_name} (${user.user_code}) · ${user.team_name || user.role_name || ""}`;
  }

  function showLoginGate() {
    const gate = document.getElementById("console-login-gate");
    if (!gate) return;
    gate.hidden = false;
    document.body.classList.add("is-login-open");
    setTimeout(() => document.getElementById("login-identifier")?.focus(), 40);
  }

  function hideLoginGate() {
    const gate = document.getElementById("console-login-gate");
    if (gate) gate.hidden = true;
    document.body.classList.remove("is-login-open");
  }

  async function applySignedInUser(sessionData, { announce = false } = {}) {
    saveSession(sessionData);
    const user = sessionData.user;
    ensureOperatorOption(user);
    updateSessionPill(user);
    hideLoginGate();
    // Refresh RBAC, counts, and active view under the signed-in operator
    const sel = document.getElementById("operator-select");
    if (sel) {
      sel.dispatchEvent(new Event("change", { bubbles: true }));
    } else if (typeof loadActorAccess === "function") {
      await loadActorAccess();
    }
    if (announce && typeof toast === "function") {
      toast(`Signed in as ${user.full_name} (${user.role_name || user.role_code})`, "ok");
    }
  }

  async function submitLogin({ identifier, password = "", quick_demo = false }) {
    const errEl = document.getElementById("login-error");
    const btn = document.getElementById("login-submit");
    if (errEl) { errEl.hidden = true; errEl.textContent = ""; }
    if (btn) { btn.disabled = true; btn.textContent = "Signing in…"; }
    try {
      const res = await fetch(`${AUTH_API}/login`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ identifier, password, quick_demo }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        const msg = data?.error?.message || data?.detail || "Sign-in failed. Check your credentials.";
        if (errEl) { errEl.textContent = msg; errEl.hidden = false; }
        return;
      }
      await applySignedInUser(data, { announce: true });
    } catch {
      if (errEl) { errEl.textContent = "Unable to reach the Unhold server. Please try again."; errEl.hidden = false; }
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = "Sign in to Console"; }
    }
  }

  function renderPersonaDirectory() {
    const host = document.getElementById("login-persona-grid");
    if (!host) return;
    const fn = ROLE_GROUPS[activeFilter] || ROLE_GROUPS.all;
    const q = searchQuery.trim().toLowerCase();
    const filtered = directory.filter((u) => {
      if (!fn(u)) return false;
      if (!q) return true;
      const hay = `${u.full_name} ${u.user_code} ${u.email} ${u.role_name} ${u.team_name || ""}`.toLowerCase();
      return q.split(/\s+/).every((t) => hay.includes(t));
    });
    if (!filtered.length) {
      host.innerHTML = `<div class="muted" style="grid-column:1/-1;text-align:center;padding:18px;font-size:12.5px">No personas match “${esc(searchQuery)}”.</div>`;
      return;
    }
    host.innerHTML = filtered.map((u) => `
      <button type="button" class="persona-card" data-persona-code="${esc(u.user_code)}"
              title="${esc(u.role_description || u.role_name)} — click to sign in">
        <span class="persona-avatar">${esc(initials(u.full_name))}</span>
        <span class="persona-info">
          <div class="persona-name">${esc(u.full_name)}</div>
          <div class="persona-role">${esc(u.role_name)}</div>
          <div class="persona-team">${esc(u.team_name || u.user_code)}</div>
        </span>
      </button>
    `).join("");
  }

  async function loadDirectory() {
    try {
      const res = await fetch(`${AUTH_API}/directory`);
      if (!res.ok) return;
      const data = await res.json();
      directory = data.items || [];
      populateOperatorSelect(directory);
      const hint = document.getElementById("login-pw-hint");
      if (hint && data.demo_password_hint) hint.textContent = data.demo_password_hint;
      renderPersonaDirectory();
    } catch { /* ignore */ }
  }

  function wireEvents() {
    document.getElementById("console-login-form")?.addEventListener("submit", (e) => {
      e.preventDefault();
      const identifier = document.getElementById("login-identifier")?.value.trim() || "";
      const password = document.getElementById("login-password")?.value || "";
      if (!identifier) return;
      submitLogin({ identifier, password, quick_demo: false });
    });

    document.getElementById("login-pw-toggle")?.addEventListener("click", () => {
      const inp = document.getElementById("login-password");
      const btn = document.getElementById("login-pw-toggle");
      if (!inp || !btn) return;
      const show = inp.type === "password";
      inp.type = show ? "text" : "password";
      btn.textContent = show ? "Hide" : "Show";
    });

    document.getElementById("login-persona-search")?.addEventListener("input", (e) => {
      searchQuery = e.target.value || "";
      renderPersonaDirectory();
    });

    document.getElementById("login-persona-filters")?.addEventListener("click", (e) => {
      const pill = e.target.closest("[data-persona-filter]");
      if (!pill) return;
      activeFilter = pill.dataset.personaFilter;
      document.querySelectorAll("#login-persona-filters .pill").forEach((p) =>
        p.classList.toggle("is-active", p === pill)
      );
      renderPersonaDirectory();
    });

    document.getElementById("login-persona-grid")?.addEventListener("click", (e) => {
      const card = e.target.closest("[data-persona-code]");
      if (!card) return;
      submitLogin({ identifier: card.dataset.personaCode, quick_demo: true });
    });

    document.getElementById("console-signout-btn")?.addEventListener("click", async () => {
      try { await fetch(`${AUTH_API}/logout`, { method: "POST" }); } catch { /* ignore */ }
      clearSession();
      updateSessionPill(null);
      showLoginGate();
      if (typeof toast === "function") toast("Signed out of Unhold Console.");
    });

    // Keep session pill in sync if operator-select is changed directly
    document.getElementById("operator-select")?.addEventListener("change", () => {
      const code = document.getElementById("operator-select")?.value;
      const found = directory.find((u) => u.user_code === code);
      if (found) updateSessionPill(found);
    });
  }

  async function boot() {
    wireEvents();
    await loadDirectory();
    const existing = readSession();
    if (existing) {
      window.__UNHOLD_SESSION__ = existing;
      ensureOperatorOption(existing.user);
      updateSessionPill(existing.user);
      hideLoginGate();
      // Sync RBAC for persisted operator
      const sel = document.getElementById("operator-select");
      if (sel) sel.dispatchEvent(new Event("change", { bubbles: true }));
    } else {
      showLoginGate();
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})();
