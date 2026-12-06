/* Sessions for Collections Voice (cv-sessions) and Offer Calls (of-sessions).
   Every campaign conversation, from the dialler or from Voice Footprint, laid out like the
   Voice Sessions screen. Opening one shows the shared session detail (transcript, actions,
   mood, CSAT, human QA) with the campaign outcome on top. Loaded after cv-footprint.js. */

VIEW_LOADERS["cv-sessions"] = VIEW_LOADERS["of-sessions"] = () => {
  if (!state.actorSwitching) state.selectedCallId = null;
  renderCvSessions();
};

const cvsFilters = () => (cv.sessFilters ||= { source: "", campaign: "" });
const CVS_WARN = new Set(["HUMAN_REQUESTED", "DISPUTE_RAISED", "NO_MARKETING", "TECHNICAL_FAILURE"]);
const cvsTone = (r) => (r.positive ? "ok" : CVS_WARN.has(r.disposition) ? "warn" : "plain");
const cvsDuration = (sec) => `${Math.floor((sec || 0) / 60)}m ${(sec || 0) % 60}s`;

async function renderCvSessions() {
  const body = $(`#${cvPfx()}-sessions-body`);
  if (!body) return;
  if (state.selectedCallId) return showCallDetail(state.selectedCallId);
  body.innerHTML = skeleton("kpis") + skeleton("table", 6);
  const f = cvsFilters();
  const q = new URLSearchParams();
  if (f.source) q.set("source", f.source);
  if (f.campaign) q.set("campaign_id", f.campaign);
  try {
    const d = await api(`${cvApi()}/sessions?${q}`);
    if (state.selectedCallId) return;
    cv.sessions = d.items;
    const k = d.kpis;
    const offers = cvKind() === "OFFERS";
    body.innerHTML = `
      <div class="kpis">
        <div class="kpi"><span class="l">Sessions</span><span class="v">${k.sessions}</span><span class="n">${f.source || f.campaign ? "Matching the filters" : "Connected campaign calls"}</span></div>
        <div class="kpi ok"><span class="l">${offers ? "Accepted or deferred" : "Promise, payment or callback"}</span><span class="v">${k.positive}</span><span class="n">${k.sessions ? Math.round((k.positive / k.sessions) * 100) : 0}% of sessions</span></div>
        <div class="kpi ${k.escalated ? "warn" : ""}"><span class="l">Asked for a person</span><span class="v">${k.escalated}</span><span class="n">Escalated or human requested</span></div>
        <div class="kpi"><span class="l">Agent CSAT</span><span class="v">${k.avg_csat != null ? `${k.avg_csat}/5` : "—"}</span><span class="n">${k.awaiting_eval} awaiting human QA</span></div>
      </div>
      <div class="card" style="padding:0">
        <div class="toolbar" style="padding:12px 14px 0;flex-wrap:wrap;gap:10px">
          <div class="tabs" style="margin:0;border:0;padding:0" role="tablist" aria-label="Where the call came from">${[["", "All"], ["DIALLER", "Dialler"], ["FOOTPRINT", "Voice Footprint"]].map(([v, l]) =>
            `<button class="tab ${f.source === v ? "is-active" : ""}" role="tab" aria-selected="${f.source === v}" data-cvs-source="${v}">${l}</button>`).join("")}</div>
          <select id="cvs-campaign" aria-label="Campaign" style="max-width:280px">${cvOpts(d.campaigns.map((c) => ({ code: c.campaign_id, label: c.name })), f.campaign, "All campaigns")}</select>
          <span class="grow"></span><span class="muted mono">${d.count} session${d.count === 1 ? "" : "s"}</span>
        </div>
        <div class="table-wrap" style="margin-top:8px"><table class="data">
          <thead><tr><th>Started</th><th>Campaign</th><th>Customer</th><th>Placed by</th><th>Outcome</th><th>Mood</th><th class="num">Agent CSAT</th><th class="num">Confidence</th><th>Human Eval</th><th class="num">Duration</th></tr></thead>
          <tbody>${d.items.map((r) => {
            const mood = r.mood || "—";
            const moodTone = ["POSITIVE", "CALM"].includes(mood) ? "ok" : (["FRUSTRATED", "DISTRESSED", "ANGRY"].includes(mood) ? "bad" : "plain");
            const ev = r.human_eval_rating
              ? badge(`★ ${r.human_eval_rating}/5 · ${humanize(r.human_eval_verdict || "PASS")}`, r.human_eval_verdict === "FAIL" ? "bad" : (r.human_eval_verdict === "NEEDS_COACHING" ? "warn" : "ok"))
              : `<span class="muted">Pending</span>`;
            return `<tr class="row-link ${r.escalated ? "row-risk" : ""}" tabindex="0" data-cvs-open="${esc(r.session_id)}">
              <td style="white-space:nowrap"><a href="#" class="entity-link" data-cvs-open="${esc(r.session_id)}">${shortDateTime(r.started_at)}</a></td>
              <td>${esc(r.campaign)}<div class="muted cvs-sub">attempt ${r.attempt_no}</div></td>
              <td>${esc(r.customer || "—")}<div class="mono muted cvs-sub">${esc(r.account_ref || "")}</div></td>
              <td>${esc(r.source)}</td>
              <td>${badge(r.disposition_label, cvsTone(r))}</td>
              <td>${mood === "—" ? "—" : badge(humanize(mood), moodTone)}${r.care_flag ? ` <span class="badge danger">${esc(humanize(r.care_flag))}</span>` : ""}</td>
              <td class="num">${r.agent_csat_score != null ? `<strong>${r.agent_csat_score}/5</strong>` : "—"}</td>
              <td class="num">${r.confidence_pct == null ? "—" : `<span class="${r.confidence_pct < 60 ? "cvs-low" : ""}">${r.confidence_pct}%</span>`}</td>
              <td>${ev}</td>
              <td class="num">${cvsDuration(r.duration_seconds)}</td></tr>`;
          }).join("") || `<tr><td colspan="10">${emptyCta({ icon: "wave", title: f.source || f.campaign ? "No sessions match" : "No campaign calls yet",
            text: f.source || f.campaign ? "Clear the filters to see every call." : "Calls appear here once the dialler runs a slot or you place a call on Voice Footprint.",
            cta: `<button class="btn btn-sm btn-secondary" data-go="${cvPfx()}-footprint">Go to Voice Footprint</button>` })}</td></tr>`}</tbody>
        </table></div>
      </div>`;
  } catch (e) { body.innerHTML = errorCard(e, `${cvPfx()}-sessions`); }
}

/* The campaign side of a session, shown above the shared session detail. */
function cvsContextHtml(r) {
  if (!r) return "";
  return `<div class="card cvs-context">
    <div class="card-head" style="margin-bottom:10px"><div><h2>Campaign call · ${esc(r.campaign)}</h2>
      <p class="hint">${esc(r.source)} · attempt ${r.attempt_no}${r.customer ? ` · ${esc(r.customer)} ${esc(r.account_ref || "")}` : ""}</p></div>
      <button class="btn btn-quiet btn-sm" data-cv-monitor="${esc(r.campaign_id)}">Campaign monitoring</button></div>
    <div class="grid grid-3" style="gap:10px">
      <div class="kv"><span class="k">Call outcome</span><span class="v">${badge(r.disposition_label, cvsTone(r))}</span></div>
      <div class="kv"><span class="k">Campaign rule applied</span><span class="v">${esc(r.next_action || "—")}</span></div>
      <div class="kv"><span class="k">What happened next</span><span class="v">${esc(r.action_status || "—")}</span></div>
    </div></div>`;
}

async function cvsOpen(sessionId) {
  let r = (cv.sessions || []).find((x) => x.session_id === sessionId);
  if (!r) {
    const d = await api(`${cvApi()}/sessions?limit=300`).catch(() => ({ items: [] }));
    r = d.items.find((x) => x.session_id === sessionId);
  }
  state.sessionContextHtml = cvsContextHtml(r);
  state.selectedCallId = sessionId;
  const view = `${cvPfx()}-sessions`;
  if (state.view !== view) { history.pushState(null, "", `#/${view}`); setView(view, { noLoad: true }); }
  window.scrollTo({ top: 0 });
  return showCallDetail(sessionId);
}

document.addEventListener("click", (e) => {
  const open = e.target.closest("[data-cvs-open]");
  if (open) { e.preventDefault(); return cvsOpen(open.dataset.cvsOpen); }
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
