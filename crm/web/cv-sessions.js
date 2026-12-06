/* Voice Sessions for Collections Voice (cv-sessions) and Offer Calls (of-sessions).
   Every campaign conversation, from the dialler or from Voice Footprint, laid out like the
   Voice Sessions screen. Opening one shows the shared session detail (transcript, actions,
   mood, CSAT, human QA) with the campaign outcome on top. Loaded after cv-footprint.js. */

VIEW_LOADERS["cv-sessions"] = VIEW_LOADERS["of-sessions"] = () => {
  if (!state.actorSwitching) state.selectedCallId = null;
  renderCvSessions();
};

const cvsFilters = () => (cv.sessFilters ||= { source: "", campaign: "", escalated: false });
const CVS_WARN = new Set(["HUMAN_REQUESTED", "DISPUTE_RAISED", "NO_MARKETING", "TECHNICAL_FAILURE"]);
const cvsTone = (r) => (r.positive ? "ok" : CVS_WARN.has(r.disposition) ? "warn" : "plain");
const cvsSource = (src) => String(src || "").replace(" · scripted customer", "").replace("Voice Footprint", "Footprint");
const cvsDuration = (sec) => `${Math.floor((sec || 0) / 60)}m ${(sec || 0) % 60}s`;

/* Laid out exactly like Voice Sessions (renderCallsWB): 14-day KPI tiles with sparklines, the same
   toolbar (source tabs, Escalated only), the same columns, a Recording column with playback,
   and the shared session detail. Only the campaign-specific words and columns differ. */
async function renderCvSessions() {
  const body = $(`#${cvPfx()}-sessions-body`);
  if (!body) return;
  if (state.selectedCallId) return showCallDetail(state.selectedCallId);
  body.innerHTML = skeleton("kpis") + skeleton("table", 6);
  const f = cvsFilters();
  const q = new URLSearchParams();
  if (f.source) q.set("source", f.source);
  if (f.campaign) q.set("campaign_id", f.campaign);
  if (f.escalated) q.set("escalated", "true");
  try {
    const d = await api(`${cvApi()}/sessions?${q}`);
    if (state.selectedCallId) return;
    cv.sessions = d.items;
    const s = d.trends?.series || [];
    const sum = (k) => s.reduce((acc, x) => acc + x[k], 0);
    const offers = cvKind() === "OFFERS";
    const awaiting = d.kpis.awaiting_eval;
    body.innerHTML = `
      <div class="kpis">
        <div class="kpi"><span class="l">Sessions · 14 days</span><span class="v">${sum("sessions")}</span><span class="n">per day</span>${sparkline(s.map((x) => x.sessions))}</div>
        <div class="kpi ok"><span class="l">${offers ? "Accepted or deferred" : "Promise, payment or callback"}</span><span class="v">${((d.trends?.positive_bp || 0) / 100).toFixed(1)}%</span><span class="n">${offers ? "Customer said yes or later" : "Customer committed to a next step"}</span>${sparkline(s.map((x) => x.positive))}</div>
        <button class="kpi ${f.escalated ? "warn" : ""}" data-cvs-esc="1"><span class="l">Escalated</span><span class="v">${sum("escalated")}</span><span class="n">${f.escalated ? "Filtered — click to clear" : "Click to filter"}</span>${sparkline(s.map((x) => x.escalated))}</button>
        <div class="kpi"><span class="l">Tool calls</span><span class="v">${sum("tool_calls")}</span><span class="n">${offers ? "Offer look-ups, intents, escalations" : "Look-ups, promises, callbacks"}</span>${sparkline(s.map((x) => x.tool_calls))}</div>
      </div>
      <div class="card" style="padding:0">
        <div class="toolbar" style="padding:12px 14px 0">
          <div class="tabs" style="margin:0;border:0;padding:0" role="tablist" aria-label="Where the call came from">${[["", "All"], ["DIALLER", "Dialler"], ["FOOTPRINT", "Voice Footprint"]].map(([v, l]) =>
            `<button class="tab ${f.source === v ? "is-active" : ""}" role="tab" aria-selected="${f.source === v}" data-cvs-source="${v}">${l}</button>`).join("")}</div>
          <label class="rbac-feat" style="font-size:12.5px"><input type="checkbox" data-cvs-esc="1" ${f.escalated ? "checked" : ""}/> Escalated only</label>
          <select id="cvs-campaign" aria-label="Campaign" style="max-width:240px">${cvOpts(d.campaigns.map((c) => ({ code: c.campaign_id, label: c.name })), f.campaign, "All campaigns")}</select>
          <span class="grow"></span><span class="muted mono">${d.count} session${d.count === 1 ? "" : "s"}${awaiting ? ` · ${awaiting} awaiting human QA` : ""}</span>
        </div>
        <div class="table-wrap" style="margin-top:8px"><table class="data">
          <thead><tr><th>Started</th><th class="rec-col"><span class="sr-only">Recording</span></th><th>Agent</th><th>Campaign</th><th>Customer</th><th>Outcome</th><th>Mood</th><th class="num">Agent CSAT</th><th class="num">Confidence</th><th>Human Eval</th><th class="num">Duration</th></tr></thead>
          <tbody>${d.items.map((r) => {
            const mood = r.mood || "—";
            const moodTone = ["POSITIVE", "CALM"].includes(mood) ? "ok" : (["FRUSTRATED", "DISTRESSED", "ANGRY"].includes(mood) ? "bad" : "plain");
            const ev = r.human_eval_rating
              ? badge(`★ ${r.human_eval_rating}/5 · ${humanize(r.human_eval_verdict || "PASS")}`, r.human_eval_verdict === "FAIL" ? "bad" : (r.human_eval_verdict === "NEEDS_COACHING" ? "warn" : "ok"))
              : `<span class="muted">Pending</span>`;
            return `<tr class="row-link ${r.escalated ? "row-risk" : ""}" tabindex="0" data-cvs-open="${esc(r.session_id)}">
              <td style="white-space:nowrap"><a href="#" class="entity-link" data-cvs-open="${esc(r.session_id)}">${shortDateTime(r.started_at)}</a></td>
              <td class="rec-col">${recCell(r)}</td>
              <td>${esc(r.agent_name || "—")}${r.language && !/^en/.test(r.language) ? ` <span class="lang-badge">${esc(typeof languageLabel === "function" ? languageLabel(r.language) : r.language)}</span>` : ""}</td>
              <td>${esc(r.campaign)}<div class="muted cvs-sub">${esc(cvsSource(r.source))} · attempt ${r.attempt_no}</div></td>
              <td>${esc(r.customer || "—")}<div class="mono muted cvs-sub">${r.mobile ? `<span class="fp-phone">${esc(r.mobile)}</span>` : ""}${esc(r.account_ref || "")}</div></td>
              <td class="cvs-outcome">${badge(r.disposition_label, cvsTone(r))}</td>
              <td>${mood === "—" ? "—" : badge(humanize(mood), moodTone)}${r.care_flag ? ` <span class="badge danger">${esc(humanize(r.care_flag))}</span>` : ""}</td>
              <td class="num">${r.agent_csat_score != null ? `<strong>${r.agent_csat_score}/5</strong>` : "—"}</td>
              <td class="num">${r.confidence_pct == null ? "—" : `<span class="${r.confidence_pct < 60 ? "cvs-low" : ""}">${r.confidence_pct}%</span>`}</td>
              <td>${ev}</td>
              <td class="num">${cvsDuration(r.duration_seconds)}</td></tr>`;
          }).join("") || `<tr><td colspan="11">${emptyCta({ icon: "wave", title: f.source || f.campaign || f.escalated ? "No sessions match" : "No campaign calls yet",
            text: f.source || f.campaign || f.escalated ? "Clear the filters to see every call." : "Calls appear here once the dialler runs a slot or you place a call on Voice Footprint.",
            cta: f.source || f.campaign || f.escalated ? "" : `<button class="btn btn-sm btn-secondary" data-go="${cvPfx()}-footprint">Go to Voice Footprint</button>` })}</td></tr>`}</tbody>
        </table></div>
      </div>`;
  } catch (e) { body.innerHTML = errorCard(e, `${cvPfx()}-sessions`); }
}

/* The campaign side of a session. In the shared detail it takes the slot the inbound screen uses
   for service requests: same card, same table shape. */
function cvsContextHtml(r) {
  if (!r) return "";
  return `<div class="card" style="margin-bottom:16px;padding:0;overflow:hidden">
    <div class="card-head" style="padding:14px 16px 12px;margin:0;border-bottom:1px solid var(--line)">
      <div><h3 style="margin:0">Campaign Outcome</h3>
        <p class="hint">What this call recorded and the rule the campaign applied when it ended.</p></div>
      <button class="btn btn-quiet btn-sm" data-cv-monitor="${esc(r.campaign_id)}">Campaign monitoring</button>
    </div>
    <div class="table-wrap"><table class="data">
      <thead><tr><th>Campaign</th><th>Placed by</th><th class="num">Attempt</th><th>Call outcome</th><th>Campaign rule applied</th><th>What happened next</th></tr></thead>
      <tbody><tr>
        <td class="strong">${esc(r.campaign)}</td>
        <td>${esc(r.source)}</td>
        <td class="num">${r.attempt_no}</td>
        <td style="white-space:nowrap">${badge(r.disposition_label, cvsTone(r))}</td>
        <td>${esc(r.next_action || "—")}</td>
        <td class="muted">${esc(r.action_status || "—")}</td>
      </tr></tbody>
    </table></div>
  </div>`;
}

async function cvsOpen(sessionId) {
  let r = (cv.sessions || []).find((x) => x.session_id === sessionId);
  if (!r) {
    const d = await api(`${cvApi()}/sessions?limit=300`).catch(() => ({ items: [] }));
    r = d.items.find((x) => x.session_id === sessionId);
  }
  state.sessionContextHtml = cvsContextHtml(r);
  state.sessionAgentName = r?.agent_name || null;
  state.selectedCallId = sessionId;
  const view = `${cvPfx()}-sessions`;
  if (state.view !== view) { history.pushState(null, "", `#/${view}`); setView(view, { noLoad: true }); }
  window.scrollTo({ top: 0 });
  return showCallDetail(sessionId);
}

document.addEventListener("click", (e) => {
  const open = e.target.closest("[data-cvs-open]");
  if (open) { e.preventDefault(); return cvsOpen(open.dataset.cvsOpen); }
  const escF = e.target.closest("[data-cvs-esc]");
  if (escF) { cvsFilters().escalated = !cvsFilters().escalated; return renderCvSessions(); }
  const src = e.target.closest("[data-cvs-source]");
  if (src) { cvsFilters().source = src.dataset.cvsSource; return renderCvSessions(); }
});

document.addEventListener("keydown", (e) => {
  if (e.key !== "Enter") return;
  const row = e.target.closest && e.target.closest("tr[data-cvs-open]");
  if (row) { e.preventDefault(); cvsOpen(row.dataset.cvsOpen); }
});

document.addEventListener("change", (e) => {
  if (e.target.id !== "cvs-campaign") return;
  cvsFilters().campaign = e.target.value;
  renderCvSessions();
});
