/* Unified Outbound Voice Sessions for Collections Voice and Offer Calls.
   Supports viewing All outbound sessions together or filtering to Collections / Offers,
   with safe null guards, non-breaking responsive table scroll, audio playback, and shared detail view. */

VIEW_LOADERS["cv-sessions"] = VIEW_LOADERS["of-sessions"] = () => {
  if (!state.actorSwitching) state.selectedCallId = null;
  if (String(state.view || "").startsWith("of-")) {
    cvsFilters().kind = "OFFERS";
  }
  renderCvSessions();
};

const cvsFilters = () => (state.outboundSessFilters ||= { kind: "ALL", source: "", campaign: "", escalated: false });
const CVS_WARN = new Set(["HUMAN_REQUESTED", "DISPUTE_RAISED", "NO_MARKETING", "TECHNICAL_FAILURE"]);
const cvsTone = (r) => (r.positive ? "ok" : CVS_WARN.has(r.disposition) ? "warn" : "plain");
const cvsSource = (src) => String(src || "").replace(" · scripted customer", "").replace("Voice Footprint", "Footprint");
const cvsDuration = (sec) => `${Math.floor((sec || 0) / 60)}m ${(sec || 0) % 60}s`;
const cvsSafeRec = (r) => (typeof recCell === "function" ? recCell(r) : `<span class="muted">—</span>`);

function _mergeTrends(list) {
  const byDate = new Map();
  let totalPos = 0, totalSess = 0;
  for (const t of list) {
    if (!t || !Array.isArray(t.series)) continue;
    for (const pt of t.series) {
      const cur = byDate.get(pt.date) || { date: pt.date, sessions: 0, positive: 0, escalated: 0, tool_calls: 0 };
      cur.sessions += Number(pt.sessions || 0);
      cur.positive += Number(pt.positive || 0);
      cur.escalated += Number(pt.escalated || 0);
      cur.tool_calls += Number(pt.tool_calls || 0);
      byDate.set(pt.date, cur);
      totalSess += Number(pt.sessions || 0);
      totalPos += Number(pt.positive || 0);
    }
  }
  const series = [...byDate.values()].sort((a, b) => String(a.date).localeCompare(String(b.date)));
  const positive_bp = totalSess ? Math.round((totalPos * 10000) / totalSess) : 0;
  return { series, positive_bp };
}

async function renderCvSessions() {
  const viewKey = String(state.view || "cv-sessions");
  const body = $(`#${viewKey}-body`) || $("#cv-sessions-body");
  if (!body) return;
  if (state.selectedCallId) return showCallDetail(state.selectedCallId);
  body.innerHTML = skeleton("kpis") + skeleton("table", 6);

  const f = cvsFilters();
  const q = new URLSearchParams();
  if (f.source) q.set("source", f.source);
  if (f.campaign) q.set("campaign_id", f.campaign);
  if (f.escalated) q.set("escalated", "true");

  const canCv = typeof canModule !== "function" || canModule("cv-sessions");
  const canOf = typeof canModule !== "function" || canModule("of-sessions");
  const wantCv = (f.kind === "ALL" || f.kind === "COLLECTIONS") && canCv;
  const wantOf = (f.kind === "ALL" || f.kind === "OFFERS") && canOf;

  try {
    const reqs = [];
    if (wantCv) reqs.push(api(`${CMS}/cv/sessions?${q}`).then((d) => ({ kind: "COLLECTIONS", d })).catch(() => ({ kind: "COLLECTIONS", d: null })));
    if (wantOf) reqs.push(api(`${CMS}/of/sessions?${q}`).then((d) => ({ kind: "OFFERS", d })).catch(() => ({ kind: "OFFERS", d: null })));
    const results = await Promise.all(reqs);
    if (state.selectedCallId) return;

    const items = [];
    const campaigns = [];
    const trendsList = [];
    let awaiting = 0;

    for (const { kind, d } of results) {
      if (!d) continue;
      for (const r of d.items || []) items.push({ ...r, _outboundKind: kind });
      for (const c of d.campaigns || []) campaigns.push({ ...c, _outboundKind: kind });
      if (d.trends) trendsList.push(d.trends);
      awaiting += Number(d.kpis?.awaiting_eval || 0);
    }
    items.sort((a, b) => String(b.started_at || "").localeCompare(String(a.started_at || "")));
    state._outboundSessions = items;

    const merged = _mergeTrends(trendsList);
    const s = merged.series || [];
    const sum = (k) => s.reduce((acc, x) => acc + Number(x[k] || 0), 0);
    const positiveLabel = f.kind === "OFFERS" ? "Accepted or deferred"
      : f.kind === "COLLECTIONS" ? "Promise, payment or callback" : "Positive outcomes";

    body.innerHTML = `
      <div class="kpis">
        <div class="kpi"><span class="l">Outbound sessions · 14d</span><span class="v">${sum("sessions")}</span><span class="n">across ${f.kind === "ALL" ? "Collections &amp; Offers" : humanize(f.kind)}</span>${sparkline(s.map((x) => x.sessions))}</div>
        <div class="kpi ok"><span class="l">${positiveLabel}</span><span class="v">${((merged.positive_bp || 0) / 100).toFixed(1)}%</span><span class="n">Committed or accepted</span>${sparkline(s.map((x) => x.positive))}</div>
        <button class="kpi ${f.escalated ? "warn" : ""}" data-cvs-esc="1"><span class="l">Escalated</span><span class="v">${sum("escalated")}</span><span class="n">${f.escalated ? "Filtered — click to clear" : "Click to filter"}</span>${sparkline(s.map((x) => x.escalated))}</button>
        <div class="kpi"><span class="l">Tool calls</span><span class="v">${sum("tool_calls")}</span><span class="n">Core ledger, promises, offers</span>${sparkline(s.map((x) => x.tool_calls))}</div>
      </div>
      <div class="card" style="padding:0;overflow:hidden">
        <div class="toolbar" style="padding:12px 16px 10px;border-bottom:1px solid var(--line);margin-bottom:0">
          <div class="btn-row" role="group" aria-label="Outbound type">
            ${[["ALL", "All Outbound"], ["COLLECTIONS", "Collections"], ["OFFERS", "Offers"]].map(([k, lbl]) =>
              `<button type="button" class="pill ${f.kind === k ? "is-active" : ""}" data-cvs-kind="${k}">${lbl}</button>`).join("")}
          </div>
          <div class="tabs" style="margin:0 0 0 8px;border:0;padding:0" role="tablist" aria-label="Source">
            ${[["", "All sources"], ["DIALLER", "Dialler"], ["FOOTPRINT", "Footprint"]].map(([v, l]) =>
              `<button type="button" class="tab ${f.source === v ? "is-active" : ""}" role="tab" aria-selected="${f.source === v}" data-cvs-source="${v}">${l}</button>`).join("")}
          </div>
          <label class="rbac-feat" style="font-size:12px"><input type="checkbox" data-cvs-esc="1" ${f.escalated ? "checked" : ""}/> Escalated only</label>
          <select data-cvs-campaign="1" aria-label="Campaign" style="max-width:220px;min-width:160px">
            <option value="">All campaigns</option>
            ${campaigns.map((c) => `<option value="${esc(c.campaign_id)}" ${String(c.campaign_id) === String(f.campaign || "") ? "selected" : ""}>${esc(c.name)} (${c._outboundKind === "OFFERS" ? "Offer" : "Coll."})</option>`).join("")}
          </select>
          <span class="grow"></span>
          <span class="muted mono" style="font-size:12px">${items.length} session${items.length === 1 ? "" : "s"}${awaiting ? ` · ${awaiting} awaiting QA` : ""}</span>
        </div>
        <div class="table-wrap table-scroll" style="border:0;border-radius:0;max-height:64vh">
          <table class="data">
            <thead>
              <tr>
                <th>Started</th>
                <th>Type</th>
                <th class="rec-col"><span class="sr-only">Recording</span></th>
                <th>Agent</th>
                <th>Campaign</th>
                <th>Customer</th>
                <th>Outcome</th>
                <th>Mood</th>
                <th class="num">CSAT</th>
                <th>Human QA</th>
                <th class="num">Duration</th>
              </tr>
            </thead>
            <tbody>${items.map((r) => {
              const mood = r.mood || "—";
              const moodTone = ["POSITIVE", "CALM"].includes(mood) ? "ok" : (["FRUSTRATED", "DISTRESSED", "ANGRY"].includes(mood) ? "bad" : "plain");
              const ev = r.human_eval_rating
                ? badge(`★ ${r.human_eval_rating}/5 · ${humanize(r.human_eval_verdict || "PASS")}`, r.human_eval_verdict === "FAIL" ? "bad" : (r.human_eval_verdict === "NEEDS_COACHING" ? "warn" : "ok"))
                : `<span class="muted">Pending</span>`;
              const typeBadge = r._outboundKind === "OFFERS"
                ? `<span class="badge brand">Offer</span>`
                : `<span class="badge warn">Collections</span>`;
              return `<tr class="row-link ${r.escalated ? "row-risk" : ""}" tabindex="0" data-cvs-open="${esc(r.session_id)}" data-cvs-open-kind="${esc(r._outboundKind)}">
                <td style="white-space:nowrap"><a href="#" class="entity-link" data-cvs-open="${esc(r.session_id)}" data-cvs-open-kind="${esc(r._outboundKind)}">${shortDateTime(r.started_at)}</a></td>
                <td>${typeBadge}</td>
                <td class="rec-col">${cvsSafeRec(r)}</td>
                <td>${esc(r.agent_name || "—")}${r.language && !/^en/.test(r.language) ? ` <span class="lang-badge">${esc(typeof languageLabel === "function" ? languageLabel(r.language) : r.language)}</span>` : ""}</td>
                <td>${esc(r.campaign || "—")}<div class="muted cvs-sub">${esc(cvsSource(r.source))} · #${r.attempt_no || 1}</div></td>
                <td>${esc(r.customer || "—")}<div class="mono muted cvs-sub">${r.mobile ? `<span class="fp-phone">${esc(r.mobile)}</span> ` : ""}${esc(r.account_ref || "")}</div></td>
                <td class="cvs-outcome">${badge(r.disposition_label || "Completed", cvsTone(r))}</td>
                <td>${mood === "—" ? "—" : badge(humanize(mood), moodTone)}${r.care_flag ? ` <span class="badge bad">${esc(humanize(r.care_flag))}</span>` : ""}</td>
                <td class="num">${r.agent_csat_score != null ? `<strong>${r.agent_csat_score}/5</strong>` : "—"}</td>
                <td>${ev}</td>
                <td class="num">${cvsDuration(r.duration_seconds)}</td>
              </tr>`;
            }).join("") || `<tr><td colspan="11">${emptyCta({
              icon: "wave",
              title: f.source || f.campaign || f.escalated ? "No sessions match" : "No outbound calls yet",
              text: f.source || f.campaign || f.escalated ? "Clear the filters to see all outbound calls." : "Place a live call or ring a customer's app from Outbound Voice Footprint to see sessions here.",
              cta: f.source || f.campaign || f.escalated ? "" : `<button class="btn btn-sm btn-secondary" data-go="cv-footprint">Go to Voice Footprint</button>`,
            })}</td></tr>`}</tbody>
          </table>
        </div>
      </div>`;
  } catch (e) {
    body.innerHTML = errorCard(e, viewKey);
  }
}

function cvsContextHtml(r) {
  if (!r) return "";
  return `<div class="card" style="margin-bottom:16px;padding:0;overflow:hidden">
    <div class="card-head" style="padding:14px 16px 12px;margin:0;border-bottom:1px solid var(--line)">
      <div><h3 style="margin:0">Campaign Outcome</h3>
        <p class="hint">What this call recorded and the rule the campaign applied when it ended.</p></div>
      <button class="btn btn-quiet btn-sm" data-cv-monitor="${esc(r.campaign_id)}">Campaign monitoring</button>
    </div>
    <div class="table-wrap"><table class="data">
      <thead><tr><th>Campaign</th><th>Type</th><th>Placed by</th><th class="num">Attempt</th><th>Call outcome</th><th>Campaign rule applied</th><th>What happened next</th></tr></thead>
      <tbody><tr>
        <td class="strong">${esc(r.campaign || "—")}</td>
        <td>${r._outboundKind === "OFFERS" ? `<span class="badge brand">Offer</span>` : `<span class="badge warn">Collections</span>`}</td>
        <td>${esc(r.source || "—")}</td>
        <td class="num">${r.attempt_no || 1}</td>
        <td style="white-space:nowrap">${badge(r.disposition_label || "Completed", cvsTone(r))}</td>
        <td>${esc(r.next_action || "—")}</td>
        <td class="muted">${esc(r.action_status || "—")}</td>
      </tr></tbody>
    </table></div>
  </div>`;
}

async function cvsOpen(sessionId, kindHint) {
  const all = state._outboundSessions || [];
  let r = all.find((x) => x.session_id === sessionId);
  if (!r) {
    const pfx = kindHint === "OFFERS" ? "of" : "cv";
    const d = await api(`${CMS}/${pfx}/sessions?limit=300`).catch(() => ({ items: [] }));
    r = (d.items || []).find((x) => x.session_id === sessionId);
    if (r) r._outboundKind = kindHint || "COLLECTIONS";
  }
  state.sessionContextHtml = cvsContextHtml(r);
  state.sessionAgentName = r?.agent_name || null;
  state.selectedCallId = sessionId;
  const view = String(state.view || "").endsWith("-sessions") ? state.view : "cv-sessions";
  if (state.view !== view) { history.pushState(null, "", `#/${view}`); setView(view, { noLoad: true }); }
  window.scrollTo({ top: 0 });
  return showCallDetail(sessionId);
}

document.addEventListener("click", (e) => {
  const open = e.target.closest("[data-cvs-open]");
  if (open) { e.preventDefault(); return cvsOpen(open.dataset.cvsOpen, open.dataset.cvsOpenKind); }
  const kindBtn = e.target.closest("[data-cvs-kind]");
  if (kindBtn) { cvsFilters().kind = kindBtn.dataset.cvsKind; cvsFilters().campaign = ""; return renderCvSessions(); }
  const escF = e.target.closest("[data-cvs-esc]");
  if (escF) { cvsFilters().escalated = !cvsFilters().escalated; return renderCvSessions(); }
  const src = e.target.closest("[data-cvs-source]");
  if (src) { cvsFilters().source = src.dataset.cvsSource; return renderCvSessions(); }
});

document.addEventListener("keydown", (e) => {
  if (e.key !== "Enter") return;
  const row = e.target.closest && e.target.closest("tr[data-cvs-open]");
  if (row) { e.preventDefault(); cvsOpen(row.dataset.cvsOpen, row.dataset.cvsOpenKind); }
});

document.addEventListener("change", (e) => {
  if (!e.target.matches?.("[data-cvs-campaign]")) return;
  cvsFilters().campaign = e.target.value;
  renderCvSessions();
});
