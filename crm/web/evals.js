/* Agent evals: run history, failures, comparison, trend, and starting new runs.
 *
 * Loaded after prompts.js. It registers one view ("evals") with the loader the other
 * screens use; it does not change any existing function.
 *
 * What the screen shows, and why:
 *  - the latest scripted and live results at a glance, plus what the last live run cost;
 *  - a "Run evaluations" card with a plan preview (cases, estimated cost and time). A live run
 *    spends real money, so it needs an explicit inline confirmation before it is started;
 *  - live progress of the running job (polled every 2 s, only while this screen is open);
 *  - run history, a run detail (failures first, then breakdowns, then every result), a
 *    case transcript, a two-run comparison, and a pass-rate trend.
 * Everything written to the page goes through esc(): case text, replies and reasons are data.
 */
(function () {
  "use strict";
  const DIMS = ["intent", "workflow", "tools", "policy", "resolution", "conversation"];
  const SEV = ["CRITICAL", "HIGH", "MEDIUM", "LOW"];
  const PAGE = 50;
  const POLL_MS = 2000;

  const ev = {
    // run card
    engine: "fake", agent: "", language: "", severity: "", plan: null, planErr: "", planBusy: false,
    planSeq: 0, opts: { agents: [], languages: [], severities: [] }, optKey: "", confirming: false, starting: false,
    // lists
    runs: [], runsErr: "", latest: { fake: null, live: null }, picks: [], trend: null, trendErr: "", trendEngine: "fake",
    // job
    job: null, dismissed: "", timer: null, ticking: false, wasRunning: false,
    // detail / compare
    mode: "list", runId: null, detail: null, detailErr: "", cmp: null, cmpErr: "", caseOpen: null, resSeq: 0,
    res: { status: "all", agent: "", language: "", severity: "", q: "", offset: 0, data: null, err: "" },
  };

  const root = () => document.getElementById("evals-body");
  const can = (f) => (typeof canFeature === "function" ? canFeature("evals", f) : true);
  const canRun = () => can("run_evals") || can("run_evals_live");
  const isOpen = () => !!root() && (typeof state === "undefined" || state.view === "evals");
  const put = (id, html) => { const el = document.getElementById(id); if (el) el.innerHTML = html; };
  const enc = encodeURIComponent;
  const U = (path) => `${CMS}/unhold/evals/${path}`;
  const qs = (o) => {
    const p = new URLSearchParams();
    Object.entries(o).forEach(([k, v]) => { if (v !== "" && v !== null && v !== undefined) p.set(k, v); });
    const s = p.toString();
    return s ? `?${s}` : "";
  };

  /* ---------- formatting ---------- */
  const num = (v, d = 0) => { const n = Number(v); return Number.isFinite(n) ? n : d; };
  const pct = (v) => `${Math.round(num(v) * 10) / 10}%`;
  const tone = (p) => (num(p) >= 95 ? "ok" : num(p) >= 80 ? "warn" : "bad");
  const nice = (s) => String(s ?? "").replace(/_/g, " ");
  const errText = (e) => `${e && e.code ? `${e.code}: ` : ""}${(e && e.message) || "Something went wrong"}`;
  const usd = (v) => {
    if (v === null || v === undefined || Number.isNaN(Number(v))) return "—";
    const n = Number(v);
    return `$${n > 0 && n < 0.01 ? n.toFixed(3) : n.toFixed(2)}`;
  };
  const mins = (m) => (num(m) < 1 ? "under a minute" : `${Math.round(num(m))} min`);
  function when(v, withYear) {
    if (!v) return "—";
    const d = new Date(v);
    if (Number.isNaN(d.getTime())) return String(v);
    return withYear ? d.toLocaleDateString("en-IN", { day: "2-digit", month: "short", year: "numeric" })
      : d.toLocaleString("en-IN", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" });
  }
  function span(from, to) {
    const a = new Date(from).getTime(), b = to ? new Date(to).getTime() : Date.now();
    if (!Number.isFinite(a) || !Number.isFinite(b)) return "—";
    const s = Math.max(0, Math.round((b - a) / 1000));
    return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m ${s % 60}s`;
  }
  const bdg = (text, t) => `<span class="badge ${t || ""}">${esc(text)}</span>`;
  const sevTone = (s) => (s === "CRITICAL" || s === "HIGH" ? "bad" : s === "MEDIUM" ? "warn" : "plain");
  const sevBadge = (s) => bdg(nice(s || "—").toLowerCase(), sevTone(String(s || "").toUpperCase()));
  const sevRank = (s) => { const i = SEV.indexOf(String(s || "").toUpperCase()); return i < 0 ? 9 : i; };
  const statusBadge = (s) => bdg(nice(s || "—").toLowerCase(), s === "PASSED" ? "ok" : s === "FAILED" ? "bad" : "brand");
  const engineName = (e) => (String(e).toLowerCase() === "live" ? "Live" : "Scripted");
  const engineBadge = (e) => bdg(engineName(e), String(e).toLowerCase() === "live" ? "info" : "plain");
  const bar = (p) => `<div class="ev-bar ${tone(p)}" aria-hidden="true"><i style="width:${Math.max(0, Math.min(100, num(p)))}%"></i></div>`;
  const empty = (title, text) => `<div class="empty-state"><h2>${esc(title)}</h2><p>${esc(text)}</p></div>`;
  const opt = (v, label, sel) => `<option value="${esc(v)}" ${v === sel ? "selected" : ""}>${esc(label)}</option>`;

  /* ---------- skeleton of the screen ---------- */
  function shell() {
    root().innerHTML = `<div id="ev-top" class="ev-sec"><div id="ev-kpis"></div><div id="ev-run"></div></div>
      <div id="ev-job"></div><div id="ev-main" class="ev-sec"></div>`;
  }

  function renderAll() {
    if (!root()) return;
    const top = document.getElementById("ev-top");
    if (top) top.hidden = ev.mode !== "list";
    renderKpis(); renderRun(); renderJob(); renderMain();
  }

  async function load() {
    const body = root();
    if (!body) return;
    if (typeof canModule === "function" && !canModule("evals")) {
      body.innerHTML = `<div class="card"><p class="hint">Agent evals are a separate module, which your role does not include.</p></div>`;
      return;
    }
    if (!can("view_evals") && !canRun()) {
      body.innerHTML = `<div class="card"><p class="hint">Your role does not include viewing or running evaluations.</p></div>`;
      return;
    }
    if (!can("run_evals") && can("run_evals_live")) ev.engine = "live";
    ev.mode = "list"; ev.caseOpen = null; ev.confirming = false;
    shell();
    renderAll();
    if (can("view_evals")) put("ev-main", skeleton("table", 8));
    await Promise.all([can("view_evals") ? loadLists() : null, canRun() ? loadPlan() : null, refreshJob()]);
  }

  /* ---------- headline tiles ---------- */
  function renderKpis() {
    if (!can("view_evals")) return put("ev-kpis", "");
    const tile = (label, run, hint) => {
      if (!run) return `<div class="kpi"><span class="l">${esc(label)}</span><span class="v">—</span><span class="n">${esc(hint)}</span></div>`;
      const p = num(run.pass_rate_pct);
      return `<button class="kpi ${tone(p)}" data-ev="open-run" data-id="${esc(run.eval_run_id)}">
        <span class="l">${esc(label)}</span><span class="v">${pct(p)}</span>
        <span class="n">${num(run.passed_cases)} of ${num(run.total_cases)} cases · ${esc(when(run.started_at, true))}</span></button>`;
    };
    const live = ev.latest.live;
    put("ev-kpis", `<div class="kpis">
      ${tile("Scripted · latest", ev.latest.fake, "No scripted run yet. It is free and takes about a minute.")}
      ${tile("Live · latest", live, "No live run yet. Live runs use the real model and cost money.")}
      <div class="kpi"><span class="l">Last live run cost</span><span class="v">${live ? usd(live.cost_usd) : "—"}</span>
        <span class="n">${live ? `${num(live.total_cases)} cases · ${esc(when(live.started_at, true))}` : "Nothing spent yet"}</span></div></div>`);
  }

  /* ---------- run card: plan preview and start ---------- */
  function planHtml() {
    const p = ev.plan, live = ev.engine === "live";
    if (ev.planErr) return `<p class="hint">${esc(ev.planErr)}</p>`;
    if (!p) return `<p class="hint">Calculating…</p>`;
    const running = p.busy || ev.starting || (ev.job && ev.job.status === "RUNNING");
    const allowed = live ? can("run_evals_live") : can("run_evals");
    const cost = p.estimated_cost_usd === null || p.estimated_cost_usd === undefined ? null : usd(p.estimated_cost_usd);
    const reason = running ? "A run is already in progress"
      : live && p.live_available === false ? "GEMINI_API_KEY is not set on the server"
      : num(p.cases) === 0 ? "No cases match these filters" : "";
    const by = Object.entries(p.by_agent || {}).map(([k, v]) => `<span class="ev-chip">${esc(k)} <b>${num(v)}</b></span>`).join("");
    const label = live ? `Run live evaluation (${cost ? `about ${cost}` : "cost unknown"})` : "Run scripted evaluation";
    const disabled = !!reason || ev.planBusy || !allowed;
    const confirm = live && ev.confirming && !disabled ? `<div class="ev-confirm" role="alertdialog" aria-label="Confirm live run">
        <strong>This run costs real money.</strong>
        <p>${num(p.cases)} cases will be sent to the live Gemini model. Estimated cost ${esc(cost || "unknown")}, about ${esc(mins(p.estimated_minutes))}. The estimate can differ from the final bill.</p>
        <div class="btn-row"><button class="btn" data-ev="confirm-live">Yes, spend it</button>
          <button class="btn btn-secondary" data-ev="cancel-confirm">Not now</button></div></div>` : "";
    return `<div class="ev-plan"><div><strong>${num(p.cases)}</strong> cases would run${live ? ` · estimated cost <strong>${esc(cost || "unknown")}</strong>` : ""}
        · about <strong>${esc(mins(p.estimated_minutes))}</strong></div>
      ${by ? `<div class="ev-chips">${by}</div>` : ""}${p.note ? `<p class="hint">${esc(p.note)}</p>` : ""}</div>
      ${confirm}
      <div class="btn-row" style="margin-top:12px">
        ${allowed ? `<button class="btn" data-ev="run" data-val="${live ? "live" : "fake"}" ${disabled ? "disabled" : ""}>${esc(label)}</button>`
          : `<span class="hint">Your role cannot start ${live ? "live" : "scripted"} runs.</span>`}
        ${reason && allowed ? `<span class="hint">${esc(reason)}</span>` : ""}</div>`;
  }
  const renderPlan = () => put("ev-plan-out", planHtml());

  function renderRun() {
    if (!canRun()) return put("ev-run", "");
    const o = ev.opts;
    const sel = (key, label, items, all) => `<div class="field"><label for="ev-f-${key}">${label}</label>
      <select id="ev-f-${key}" data-evp="${key}">${opt("", all, ev[key])}${items.map((x) => opt(x, nice(x), ev[key])).join("")}</select></div>`;
    const pill = (engine, title, sub, ok) => `<button class="pill ${ev.engine === engine ? "is-active" : ""}" data-ev="engine" data-val="${engine}" ${ok ? "" : "disabled"}
      title="${esc(ok ? "" : "Your role cannot start this kind of run")}">${esc(title)} <span class="ev-pill-sub">${esc(sub)}</span></button>`;
    put("ev-run", `<div class="card"><div class="card-head"><div><h2>Run evaluations</h2>
        <div class="muted" style="font-size:11.5px">Replays test conversations against the voice agents and scores each one.</div></div></div>
      <div class="btn-row" role="group" aria-label="Engine">
        ${pill("fake", "Scripted", "free, about a minute", can("run_evals"))}
        ${pill("live", "Live", "real Gemini model, costs money", can("run_evals_live"))}</div>
      <div class="ev-filters">${sel("agent", "Agent", o.agents, "All agents")}${sel("language", "Language", o.languages, "All languages")}
        ${sel("severity", "Severity", o.severities, "All severities")}</div>
      <div id="ev-plan-out">${planHtml()}</div></div>`);
  }

  async function loadPlan() {
    const seq = ++ev.planSeq;
    ev.planBusy = true; renderPlan();
    try {
      const p = await api(U(`plan${qs({ engine: ev.engine, agent: ev.agent, language: ev.language, severity: ev.severity })}`));
      if (seq !== ev.planSeq) return;
      ev.plan = p; ev.planErr = ""; ev.planBusy = false;
      const o = { agents: p.agents || ev.opts.agents, languages: p.languages || ev.opts.languages, severities: p.severities || ev.opts.severities };
      const key = JSON.stringify(o);
      ev.opts = o;
      if (key !== ev.optKey) { ev.optKey = key; renderRun(); } else renderPlan();
    } catch (e) {
      if (seq !== ev.planSeq) return;
      ev.plan = null; ev.planErr = errText(e); ev.planBusy = false; renderPlan();
    }
  }

  async function startRun(engine) {
    ev.starting = true; renderPlan();
    try {
      const j = await api(U("jobs"), { method: "POST", body: {
        engine, agent: ev.agent || null, language: ev.language || null, severity: ev.severity || null,
        confirm_live: engine === "live" } });
      ev.confirming = false; ev.job = j; ev.wasRunning = !!j && j.status === "RUNNING";
      toast(`${engineName(engine)} evaluation started.`, "ok");
      renderJob();
      if (ev.wasRunning) startPolling(); else if (j) await jobEnded(j);
    } catch (e) {
      ev.confirming = false; toast(errText(e), "error");
    } finally { ev.starting = false; await loadPlan(); }
  }

  /* ---------- job progress ---------- */
  function renderJob() {
    const j = ev.job;
    if (!j) return put("ev-job", "");
    const log = (j.log_tail || []).length ? `<pre class="ev-log">${esc(j.log_tail.slice(-8).join("\n"))}</pre>` : "";
    if (j.status === "RUNNING") {
      const total = num(j.total), done = num(j.done), p = total ? Math.min(100, (done / total) * 100) : 0;
      return put("ev-job", `<div class="card" aria-live="polite"><div class="card-head"><div><h2>${esc(engineName(j.engine))} evaluation running</h2>
          <div class="muted" style="font-size:11.5px">${esc(j.scope || "all agents")} · elapsed ${esc(span(j.started_at))}</div></div>
          ${canRun() ? `<button class="btn btn-secondary btn-sm" data-ev="cancel-job" data-id="${esc(j.job_id)}">Cancel</button>` : ""}</div>
        <div class="ev-bar brand big" role="progressbar" aria-valuemin="0" aria-valuemax="${total}" aria-valuenow="${done}"><i style="width:${p}%"></i></div>
        <div class="ev-progress-meta"><strong>${done} of ${total}</strong> cases${j.current_case ? ` · now <span class="mono">${esc(j.current_case)}</span>` : ""}</div>${log}</div>`);
    }
    if (j.status === "FAILED" && j.job_id !== ev.dismissed) {
      return put("ev-job", `<div class="card ev-failed"><div class="card-head"><h2>The last evaluation run failed</h2>
          <button class="btn btn-quiet btn-sm" data-ev="dismiss-job" data-id="${esc(j.job_id)}">Dismiss</button></div>
        <p style="margin:0">${esc(j.error || "No error message was recorded.")}</p>${log}</div>`);
    }
    put("ev-job", "");
  }

  function startPolling() { if (!ev.timer) ev.timer = setInterval(tick, POLL_MS); }
  function stopPolling() { if (ev.timer) { clearInterval(ev.timer); ev.timer = null; } }
  async function tick() {
    if (!isOpen()) { stopPolling(); return; }     // the operator left this screen
    if (ev.ticking) return;                        // a slow response must not stack requests
    ev.ticking = true;
    try { await refreshJob(); } finally { ev.ticking = false; }
  }

  async function refreshJob() {
    let j;
    try { j = (await api(U("jobs/current"))).job || null; } catch { return; } // keep polling through a blip
    const was = ev.wasRunning;
    ev.job = j; ev.wasRunning = !!j && j.status === "RUNNING";
    renderJob();
    if (ev.wasRunning) startPolling(); else stopPolling();
    if (was && !ev.wasRunning) await jobEnded(j);
  }

  async function jobEnded(j) {
    const s = j && j.status;
    if (s === "FAILED") toast(`Evaluation failed: ${j.error || "unknown error"}`, "error");
    else if (s === "CANCELLED") toast("Evaluation cancelled.", "ok");
    else toast("Evaluation finished.", "ok");
    await loadLists();
    if (canRun()) loadPlan();
    if (j && j.eval_run_id && can("view_evals") && isOpen()) openRun(j.eval_run_id);
  }

  /* ---------- run history and trend ---------- */
  async function loadLists() {
    if (!can("view_evals")) return;
    try { ev.runs = (await api(U(`runs${qs({ limit: 50 })}`))).items || []; ev.runsErr = ""; }
    catch (e) { ev.runs = []; ev.runsErr = errText(e); }
    ev.picks = ev.picks.filter((id) => ev.runs.some((r) => r.eval_run_id === id));
    for (const eng of ["fake", "live"]) {
      const done = (r) => String(r.engine).toLowerCase() === eng && r.status !== "RUNNING";
      let r = ev.runs.find(done) || null;
      // the latest 50 may all be one engine: ask for the other one directly
      if (!r && !ev.runsErr) { try { r = ((await api(U(`runs${qs({ engine: eng, limit: 3 })}`))).items || []).find((x) => x.status !== "RUNNING") || null; } catch { r = null; } }
      ev.latest[eng] = r;
    }
    renderKpis();
    if (ev.mode === "list") renderMain();   // show the runs now; the trend fills in after
    await loadTrend();
  }

  async function loadTrend() {
    ev.trend = null; ev.trendErr = "";
    if (ev.mode === "list") put("ev-trend", trendHtml());
    try { ev.trend = await api(U(`trend${qs({ engine: ev.trendEngine, limit: 30 })}`)); }
    catch (e) { ev.trendErr = errText(e); }
    if (ev.mode === "list") put("ev-trend", trendHtml());
  }

  function runsHtml() {
    if (ev.runsErr) return `<div class="card"><p class="hint">${esc(ev.runsErr)}</p></div>`;
    if (!ev.runs.length) return `<div class="card">${empty("No evaluation runs yet",
      "A scripted run is free and takes about a minute. Start one above to see how each voice agent performs.")}</div>`;
    const rows = ev.runs.map((r) => {
      const p = num(r.pass_rate_pct), live = String(r.engine).toLowerCase() === "live";
      return `<tr class="ev-click" data-ev="open-run" data-id="${esc(r.eval_run_id)}">
        <td data-ev="noop"><input type="checkbox" data-ev="pick" data-id="${esc(r.eval_run_id)}" aria-label="Select run for comparison" ${ev.picks.includes(r.eval_run_id) ? "checked" : ""}></td>
        <td>${esc(when(r.started_at))}</td><td>${engineBadge(r.engine)}</td><td>${esc(r.scope || "all agents")}</td>
        <td><div class="ev-rate"><span class="ev-rate-n">${pct(p)}</span>${bar(p)}</div></td>
        <td class="num">${num(r.passed_cases)}/${num(r.total_cases)}</td><td class="num">${num(r.failed_cases)}</td>
        <td class="num">${live ? usd(r.cost_usd) : "—"}</td><td>${statusBadge(r.status)}</td><td class="muted">${esc(r.triggered_by || "—")}</td></tr>`;
    }).join("");
    return `<div class="card"><div class="card-head"><div><h2>Evaluation runs</h2>
        <div class="muted" style="font-size:11.5px">Newest first. Tick two runs to see which cases changed between them.</div></div>
        <button class="btn btn-secondary btn-sm" data-ev="compare" ${ev.picks.length === 2 ? "" : "disabled"}>Compare selected (${ev.picks.length}/2)</button></div>
      <div class="table-wrap"><table class="data"><thead><tr><th></th><th>Started</th><th>Engine</th><th>Scope</th><th>Pass rate</th>
        <th class="num">Passed</th><th class="num">Failed</th><th class="num">Cost</th><th>Status</th><th>By</th></tr></thead><tbody>${rows}</tbody></table></div></div>`;
  }

  /* Plain SVG line chart; colours come from CSS variables so it follows the theme. */
  function lineChart(pts) {
    const W = 640, H = 190, L = 34, R = 12, T = 12, B = 24, n = pts.length;
    const rates = pts.map((p) => num(p.pass_rate_pct));
    const lo = Math.max(0, Math.floor((Math.min(...rates) - 5) / 10) * 10), hi = 100;
    const x = (i) => (n === 1 ? (L + W - R) / 2 : L + (i * (W - L - R)) / (n - 1));
    const y = (v) => T + ((hi - Math.max(lo, Math.min(hi, v))) / (hi - lo)) * (H - T - B);
    const grid = [lo, (lo + hi) / 2, hi].map((v) => `<line class="ev-gl" x1="${L}" x2="${W - R}" y1="${y(v)}" y2="${y(v)}"/>
      <text class="ev-ax" x="${L - 6}" y="${y(v) + 3}" text-anchor="end">${Math.round(v)}%</text>`).join("");
    const line = pts.map((p, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(rates[i]).toFixed(1)}`).join(" ");
    const dots = pts.map((p, i) => `<circle class="ev-dot ${tone(rates[i])}" cx="${x(i).toFixed(1)}" cy="${y(rates[i]).toFixed(1)}" r="4" data-ev="open-run" data-id="${esc(p.eval_run_id)}">
      <title>${esc(when(p.started_at))}: ${pct(rates[i])} (${num(p.passed)} of ${num(p.total)})</title></circle>`).join("");
    return `<svg class="ev-chart" viewBox="0 0 ${W} ${H}" role="img" aria-label="Overall pass rate over the last ${n} runs, latest ${pct(rates[n - 1])}">
      ${grid}<path class="ev-line" d="${line}"/>${dots}
      <text class="ev-ax" x="${L}" y="${H - 6}">${esc(when(pts[0].started_at, true))}</text>
      <text class="ev-ax" x="${W - R}" y="${H - 6}" text-anchor="end">${esc(when(pts[n - 1].started_at, true))}</text></svg>`;
  }

  function spark(pts) {
    const w = 90, h = 24, v = pts.map((p) => num(p.pass_rate_pct)), lo = Math.min(...v), hi = Math.max(...v);
    const x = (i) => (v.length === 1 ? w / 2 : (i * (w - 4)) / (v.length - 1) + 2);
    const y = (a) => (hi === lo ? h / 2 : h - 3 - ((a - lo) / (hi - lo)) * (h - 6));
    return `<svg class="ev-spark" width="${w}" height="${h}" viewBox="0 0 ${w} ${h}" aria-hidden="true"><path class="ev-line" d="${
      v.map((a, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(a).toFixed(1)}`).join(" ")}"/></svg>`;
  }

  function trendHtml() {
    const toggle = ["fake", "live"].map((e) => `<button class="pill ${ev.trendEngine === e ? "is-active" : ""}" data-ev="trend-engine" data-val="${e}">${engineName(e)}</button>`).join(" ");
    const head = `<div class="card-head"><div><h2>Pass rate trend</h2><div class="muted" style="font-size:11.5px">Last 30 runs, oldest to newest. Click a point to open that run.</div></div>
      <div class="btn-row">${toggle}</div></div>`;
    if (ev.trendErr) return `<div class="card">${head}<p class="hint">${esc(ev.trendErr)}</p></div>`;
    if (!ev.trend) return `<div class="card">${head}<p class="hint">Loading…</p></div>`;
    const overall = ev.trend.overall || [];
    if (!overall.length) return `<div class="card">${head}<p class="hint">No ${engineName(ev.trendEngine).toLowerCase()} runs to chart yet.</p></div>`;
    const agents = Object.entries(ev.trend.by_agent || {}).filter(([, a]) => a && a.length)
      .sort((a, b) => num(a[1][a[1].length - 1].pass_rate_pct) - num(b[1][b[1].length - 1].pass_rate_pct));
    const rows = agents.map(([code, a]) => {
      const last = a[a.length - 1];
      return `<tr><td class="strong">${esc(code)}</td><td><div class="ev-rate"><span class="ev-rate-n">${pct(last.pass_rate_pct)}</span>${bar(last.pass_rate_pct)}</div></td>
        <td class="num">${num(last.passed)}/${num(last.total)}</td><td>${spark(a)}</td></tr>`;
    }).join("");
    return `<div class="card">${head}${lineChart(overall)}
      ${rows ? `<h3 class="ev-h3">Latest pass rate by agent</h3><div class="table-wrap"><table class="data"><thead><tr><th>Agent</th><th>Latest</th><th class="num">Passed</th><th>Recent runs</th></tr></thead><tbody>${rows}</tbody></table></div>` : ""}</div>`;
  }

  /* ---------- run detail ---------- */
  function renderMain() {
    if (!root()) return;
    if (ev.mode === "list") {
      put("ev-main", can("view_evals") ? `<div id="ev-runs" class="ev-sec">${runsHtml()}</div><div id="ev-trend">${trendHtml()}</div>` : "");
    } else if (ev.mode === "run") {
      put("ev-main", runHtml());
      put("ev-res-table", resTable());
      renderCase();
    } else {
      put("ev-main", cmpHtml());
      renderCase();
    }
  }

  async function openRun(id) {
    ev.mode = "run"; ev.runId = id; ev.detail = null; ev.detailErr = ""; ev.caseOpen = null;
    ev.res = { status: "all", agent: "", language: "", severity: "", q: "", offset: 0, data: null, err: "" };
    const top = document.getElementById("ev-top"); if (top) top.hidden = true;
    put("ev-main", skeleton("table", 8));
    root().scrollIntoView({ block: "start" });
    try {
      const d = await api(U(`runs/${enc(id)}`));
      if (ev.runId !== id || ev.mode !== "run") return;
      ev.detail = d;
    } catch (e) { if (ev.runId !== id) return; ev.detailErr = errText(e); }
    renderMain();
    if (ev.detail) loadResults();
  }

  function breakdownCard(title, key, rows, filterKey) {
    let list = (rows || []).slice();
    if (key === "dimension") list.sort((a, b) => DIMS.indexOf(a.key) - DIMS.indexOf(b.key));
    else if (key === "severity") list.sort((a, b) => sevRank(a.key) - sevRank(b.key));
    else list.sort((a, b) => num(a.pass_rate_pct) - num(b.pass_rate_pct) || String(a.key).localeCompare(String(b.key)));
    if (!list.length) return "";
    const body = list.map((b) => {
      const inner = `<span class="ev-brk-k">${esc(nice(b.key))}</span>${bar(b.pass_rate_pct)}<span class="ev-brk-v">${pct(b.pass_rate_pct)} <span class="muted">${num(b.passed)}/${num(b.total)}</span></span>`;
      return filterKey ? `<button class="ev-brk" data-ev="filter-by" data-dim="${filterKey}" data-val="${esc(b.key)}" title="Show these results">${inner}</button>` : `<div class="ev-brk">${inner}</div>`;
    }).join("");
    return `<div class="card"><div class="card-head"><h2 style="font-size:14px">${esc(title)}</h2></div>${body}</div>`;
  }

  function failureHtml(f, runId) {
    const checks = (f.failed_checks || []).map((c) => `<span class="ev-chip bad">${esc(nice(c.dimension))}: ${esc(nice(c.name))}</span>`).join("");
    return `<button class="ev-fail" data-ev="open-case" data-run="${esc(runId)}" data-key="${esc(f.case_key)}">
      <span class="ev-fail-top">${sevBadge(f.severity)} <span class="mono">${esc(f.case_key)}</span>
        <span class="muted">${esc([f.agent, f.language, nice(f.category)].filter(Boolean).join(" · "))}</span></span>
      ${f.scenario ? `<span class="ev-fail-scn">${esc(f.scenario)}</span>` : ""}
      ${f.failure_reason ? `<span class="ev-fail-why">${esc(f.failure_reason)}</span>` : ""}
      ${checks ? `<span class="ev-chips">${checks}</span>` : ""}</button>`;
  }

  function runHtml() {
    if (ev.detailErr) return `<div class="card"><button class="btn btn-quiet btn-sm" data-ev="back">← All runs</button><p class="hint">${esc(ev.detailErr)}</p></div>`;
    const d = ev.detail || {}, r = d.run || {}, b = d.breakdown || {}, id = r.eval_run_id || ev.runId;
    const p = num(r.pass_rate_pct), live = String(r.engine).toLowerCase() === "live";
    const fails = (d.failures || []).slice().sort((x, y) => sevRank(x.severity) - sevRank(y.severity));
    const total = num(d.failures_total, fails.length);
    const filt = (key, items, all) => `<select class="filter-select" data-evr="${key}" aria-label="${esc(all)}">${opt("", all, ev.res[key])}${items.map((x) => opt(x.key, nice(x.key), ev.res[key])).join("")}</select>`;
    return `<div class="card"><div class="card-head"><button class="btn btn-quiet btn-sm" data-ev="back">← All runs</button>
        <div class="btn-row">${statusBadge(r.status)} ${engineBadge(r.engine)}</div></div>
      <div class="ev-headline"><div class="ev-big ${tone(p)}">${pct(p)}</div><div><div class="strong">pass rate</div>
        <div class="muted">${esc(r.scope || "all agents")} · ${esc(when(r.started_at))}${r.triggered_by ? ` · by ${esc(r.triggered_by)}` : ""}</div></div></div>
      <div class="grid grid-4" style="margin-top:14px">
        <div class="stat"><div class="stat-label">Passed</div><div class="stat-value">${num(r.passed_cases)} / ${num(r.total_cases)}</div></div>
        <div class="stat"><div class="stat-label">Failed</div><div class="stat-value">${num(r.failed_cases)}</div></div>
        <div class="stat"><div class="stat-label">Cost</div><div class="stat-value">${live ? usd(r.cost_usd) : "free"}</div></div>
        <div class="stat"><div class="stat-label">Duration</div><div class="stat-value">${esc(r.started_at && r.finished_at ? span(r.started_at, r.finished_at) : "—")}</div></div></div>
      <p class="hint">Model ${esc(r.model || "—")} · build ${esc(String(r.git_sha || "—").slice(0, 7))}</p></div>
      <div id="ev-case"></div>
      <div class="card"><div class="card-head"><div><h2>Failures${total ? ` (${total})` : ""}</h2>
        <div class="muted" style="font-size:11.5px">Critical first. Click a case to read the conversation.</div></div></div>
        ${fails.length ? `<div class="ev-fails">${fails.map((f) => failureHtml(f, id)).join("")}</div>
          ${total > fails.length ? `<p class="hint">Showing ${fails.length} of ${total} failures. <button class="btn btn-quiet btn-sm" data-ev="filter-by" data-dim="status" data-val="failed">See all failed results</button></p>` : ""}`
          : `<p class="hint">No case failed in this run.</p>`}</div>
      <div class="grid grid-2">${breakdownCard("By check dimension", "dimension", b.dimension)}${breakdownCard("By severity", "severity", b.severity, "severity")}
        ${breakdownCard("By agent", "agent", b.agent, "agent")}${breakdownCard("By language", "language", b.language, "language")}
        ${breakdownCard("By category", "category", b.category)}</div>
      <div class="card" id="ev-results"><div class="card-head"><h2>All results</h2></div>
        <div class="filter-bar">
          <select class="filter-select" data-evr="status" aria-label="Result">${["all", "failed", "passed"].map((s) => opt(s, s === "all" ? "All results" : s === "failed" ? "Failed only" : "Passed only", ev.res.status)).join("")}</select>
          ${filt("agent", b.agent || [], "All agents")}${filt("language", b.language || [], "All languages")}${filt("severity", b.severity || [], "All severities")}
          <input type="search" class="search-input" data-evr="q" placeholder="Search case, scenario or reason" aria-label="Search results" value="${esc(ev.res.q)}"></div>
        <div id="ev-res-table"></div></div>`;
  }

  async function loadResults() {
    const id = ev.runId, r = ev.res, seq = ++ev.resSeq;
    put("ev-res-table", `<p class="hint">Loading…</p>`);
    try {
      const d = await api(U(`runs/${enc(id)}/results${qs({ status: r.status, agent: r.agent, language: r.language, severity: r.severity, q: r.q, limit: PAGE, offset: r.offset })}`));
      if (seq !== ev.resSeq || ev.runId !== id) return;
      r.data = d; r.err = "";
    } catch (e) { if (seq !== ev.resSeq) return; r.data = null; r.err = errText(e); }
    put("ev-res-table", resTable());
  }

  function resTable() {
    const r = ev.res, d = r.data;
    if (r.err) return `<p class="hint">${esc(r.err)}</p>`;
    if (!d) return `<p class="hint">Loading…</p>`;
    const items = d.items || [], total = num(d.total, items.length);
    if (!items.length) return `<p class="hint">No results match these filters.</p>`;
    const rows = items.map((x) => `<tr class="ev-click" data-ev="open-case" data-run="${esc(ev.runId)}" data-key="${esc(x.case_key)}">
      <td class="mono">${esc(x.case_key)}</td><td>${sevBadge(x.severity)}</td><td>${esc(x.agent || "—")}</td><td>${esc(x.language || "—")}</td>
      <td class="ev-scn" title="${esc(x.failure_reason || x.scenario || "")}">${esc(x.scenario || "—")}</td>
      <td>${bdg(x.passed ? "passed" : "failed", x.passed ? "ok" : "bad")}</td><td class="num">${x.score_pct === null || x.score_pct === undefined ? "—" : pct(x.score_pct)}</td>
      <td class="num">${x.latency_ms === null || x.latency_ms === undefined ? "—" : `${Math.round(num(x.latency_ms))} ms`}</td><td class="muted">${esc(x.evaluator || "—")}</td></tr>`).join("");
    const from = r.offset + 1, to = r.offset + items.length;
    return `<div class="table-wrap"><table class="data"><thead><tr><th>Case</th><th>Severity</th><th>Agent</th><th>Language</th><th>Scenario</th>
        <th>Result</th><th class="num">Score</th><th class="num">Latency</th><th>Evaluator</th></tr></thead><tbody>${rows}</tbody></table></div>
      <div class="pager-bar"><span>Showing ${from}–${to} of ${total}</span><span class="btn-row">
        <button class="btn btn-secondary btn-sm" data-ev="page" data-dir="-1" ${r.offset <= 0 ? "disabled" : ""}>Previous</button>
        <button class="btn btn-secondary btn-sm" data-ev="page" data-dir="1" ${to >= total ? "disabled" : ""}>Next</button></span></div>`;
  }

  /* ---------- one case: transcript, tools, checks ---------- */
  async function openCase(runId, key) {
    ev.caseOpen = { runId, key, data: null, err: "" };
    renderCase();
    const el = document.getElementById("ev-case"); if (el) el.scrollIntoView({ block: "start", behavior: "smooth" });
    try {
      const data = await api(U(`runs/${enc(runId)}/results/${enc(key)}`));
      if (!ev.caseOpen || ev.caseOpen.key !== key) return;
      ev.caseOpen.data = data;
    } catch (e) { if (!ev.caseOpen || ev.caseOpen.key !== key) return; ev.caseOpen.err = errText(e); }
    renderCase();
  }

  function judgeHtml(j) {
    if (!j || typeof j !== "object") return "";
    const rows = (o, depth) => Object.entries(o).map(([k, v]) => {
      if (Array.isArray(v) && v.every((x) => x === null || typeof x !== "object")) return `<div class="list-row"><span class="k">${esc(nice(k))}</span><span class="v">${esc(v.join(", "))}</span></div>`;
      if (v && typeof v === "object") return depth < 2 ? `<div class="ev-kvh">${esc(nice(k))}</div><div class="ev-kvi">${rows(v, depth + 1)}</div>`
        : `<div class="list-row"><span class="k">${esc(nice(k))}</span><span class="v">${esc(JSON.stringify(v))}</span></div>`;
      return `<div class="list-row"><span class="k">${esc(nice(k))}</span><span class="v">${esc(v)}</span></div>`;
    }).join("");
    return `<h3 class="ev-h3">Judge scores</h3>${rows(j, 0)}`;
  }

  function renderCase() {
    const el = document.getElementById("ev-case");
    if (!el) return;
    const o = ev.caseOpen;
    if (!o) { el.innerHTML = ""; return; }
    const head = (title, extra) => `<div class="card-head"><div><h2>Case <span class="mono">${esc(o.key)}</span></h2>${title || ""}</div>
      <div class="btn-row">${extra || ""}<button class="btn btn-quiet btn-sm" data-ev="close-case">Close</button></div></div>`;
    if (o.err) { el.innerHTML = `<div class="card">${head("")}<p class="hint">${esc(o.err)}</p></div>`; return; }
    const c = o.data;
    if (!c) { el.innerHTML = `<div class="card">${head("")}<p class="hint">Loading…</p></div>`; return; }
    const callers = c.caller_lines || [], replies = c.replies || [], states = c.states || [], agents = c.agents || [];
    let chat = "";
    for (let i = 0; i < Math.max(callers.length, replies.length); i++) {
      if (callers[i] !== undefined && callers[i] !== null) chat += `<div class="ev-msg caller"><span class="ev-who">Caller</span>${esc(callers[i])}</div>`;
      if (replies[i] !== undefined && replies[i] !== null) {
        const meta = [agents[i] && `agent ${agents[i]}`, states[i] && `state ${nice(states[i])}`].filter(Boolean).join(" · ");
        chat += `<div class="ev-msg agent"><span class="ev-who">Agent${meta ? ` · ${esc(meta)}` : ""}</span>${esc(replies[i])}</div>`;
      }
    }
    const checks = (c.checks || []).slice().sort((a, b) => Number(a.passed) - Number(b.passed));
    const reqs = (c.requests || []).map((q) => `<span class="ev-chip">${esc(nice(q.code))} · ${esc(nice(q.status))}${q.number ? ` · #${esc(q.number)}` : ""}</span>`).join("");
    const tools = (c.tools || []).map((t) => `<span class="ev-chip">${esc(t)}</span>`).join("");
    el.innerHTML = `<div class="card">${head(`<div class="muted" style="font-size:11.5px">${esc([c.agent, c.language, nice(c.category)].filter(Boolean).join(" · "))}</div>`,
        `${sevBadge(c.severity)} ${bdg(c.passed ? "passed" : "failed", c.passed ? "ok" : "bad")}`)}
      ${c.scenario ? `<p style="margin:0 0 8px">${esc(c.scenario)}</p>` : ""}
      ${c.failure_reason ? `<div class="ev-fail-why">${esc(c.failure_reason)}</div>` : ""}
      <h3 class="ev-h3">Conversation</h3>${chat ? `<div class="ev-chat">${chat}</div>` : `<p class="hint">No conversation was recorded.</p>`}
      <div class="grid grid-3" style="margin-top:14px">
        <div><h3 class="ev-h3">Tools called</h3>${tools ? `<div class="ev-chips">${tools}</div>` : `<p class="hint">None</p>`}</div>
        <div><h3 class="ev-h3">Records created</h3>${reqs ? `<div class="ev-chips">${reqs}</div>` : `<p class="hint">None</p>`}</div>
        <div><h3 class="ev-h3">Card status</h3><p style="margin:0">${esc(c.card_status ? nice(c.card_status) : "—")}</p></div></div>
      <h3 class="ev-h3">Checks</h3>${checks.length ? `<div class="table-wrap"><table class="data"><thead><tr><th>Dimension</th><th>Check</th><th>Result</th></tr></thead><tbody>${
        checks.map((k) => `<tr><td>${esc(nice(k.dimension))}</td><td>${esc(nice(k.name))}</td><td>${bdg(k.passed ? "pass" : "fail", k.passed ? "ok" : "bad")}</td></tr>`).join("")}</tbody></table></div>` : `<p class="hint">No checks recorded.</p>`}
      ${judgeHtml(c.judge)}
      ${(c.warnings || []).length ? `<h3 class="ev-h3">Warnings</h3><ul class="ev-warn">${c.warnings.map((w) => `<li>${esc(w)}</li>`).join("")}</ul>` : ""}</div>`;
  }

  /* ---------- compare two runs ---------- */
  async function openCompare() {
    const picked = ev.picks.map((id) => ev.runs.find((r) => r.eval_run_id === id)).filter(Boolean)
      .sort((x, y) => new Date(x.started_at) - new Date(y.started_at));
    if (picked.length < 2) return;
    ev.mode = "compare"; ev.cmp = null; ev.cmpErr = ""; ev.caseOpen = null;
    const top = document.getElementById("ev-top"); if (top) top.hidden = true;
    put("ev-main", skeleton("table", 8));
    const [a, b] = picked.map((r) => r.eval_run_id);
    try { const d = await api(U(`compare${qs({ a, b })}`)); if (ev.mode !== "compare") return; ev.cmp = d; }
    catch (e) { ev.cmpErr = errText(e); }
    renderMain();
  }

  function cmpHtml() {
    const back = `<button class="btn btn-quiet btn-sm" data-ev="back">← All runs</button>`;
    if (ev.cmpErr) return `<div class="card">${back}<p class="hint">${esc(ev.cmpErr)}</p></div>`;
    const d = ev.cmp || {}, c = d.counts || {}, a = d.a || {}, b = d.b || {};
    const changed = (d.changed || []).slice().sort((x, y) => (x.change === "regressed" ? 0 : 1) - (y.change === "regressed" ? 0 : 1) || sevRank(x.severity) - sevRank(y.severity));
    const side = (label, r) => `<div class="stat"><div class="stat-label">${label}</div><div class="stat-value">${pct(r.pass_rate_pct)}</div>
      <div class="stat-note">${engineName(r.engine)} · ${num(r.passed_cases)} of ${num(r.total_cases)} · ${esc(when(r.started_at))}</div></div>`;
    const delta = num(b.pass_rate_pct) - num(a.pass_rate_pct);
    const rows = changed.map((x) => {
      const reg = x.change === "regressed";
      return `<button class="ev-fail ${reg ? "" : "good"}" data-ev="open-case" data-run="${esc(b.eval_run_id)}" data-key="${esc(x.case_key)}">
        <span class="ev-fail-top">${bdg(reg ? "regressed" : "fixed", reg ? "bad" : "ok")} ${sevBadge(x.severity)} <span class="mono">${esc(x.case_key)}</span>
          <span class="muted">${esc([x.agent, x.language].filter(Boolean).join(" · "))}</span></span>
        ${x.scenario ? `<span class="ev-fail-scn">${esc(x.scenario)}</span>` : ""}
        <span class="muted">${x.a_passed ? "Passed" : "Failed"} → ${x.b_passed ? "Passed" : "Failed"}</span></button>`;
    }).join("");
    return `<div class="card"><div class="card-head">${back}</div>
      <div class="grid grid-3">${side("Earlier run (baseline)", a)}${side("Later run", b)}
        <div class="stat"><div class="stat-label">Change in pass rate</div><div class="stat-value">${delta > 0 ? "+" : ""}${Math.round(delta * 10) / 10} pts</div></div></div></div>
      <div class="kpis" style="margin:0"><div class="kpi ${num(c.regressed) ? "bad" : "ok"}"><span class="l">Regressed</span><span class="v">${num(c.regressed)}</span><span class="n">passed before, fail now</span></div>
        <div class="kpi ok"><span class="l">Fixed</span><span class="v">${num(c.fixed)}</span><span class="n">failed before, pass now</span></div>
        <div class="kpi"><span class="l">Unchanged</span><span class="v">${num(c.unchanged)}</span><span class="n">same result in both</span></div></div>
      <div id="ev-case"></div>
      <div class="card"><div class="card-head"><h2>Cases that changed</h2></div>
        ${rows ? `<div class="ev-fails">${rows}</div>` : `<p class="hint">No case changed between these two runs.</p>`}
        ${num(c.only_a) || num(c.only_b) ? `<p class="hint">${num(c.only_a)} cases only ran in the earlier run and ${num(c.only_b)} only in the later one; they are not compared.</p>` : ""}</div>`;
  }

  /* ---------- events (delegated; the screen re-renders its own sections) ---------- */
  function backToList() {
    ev.mode = "list"; ev.caseOpen = null; ev.runId = null;
    const top = document.getElementById("ev-top"); if (top) top.hidden = false;
    renderMain();
  }

  document.addEventListener("click", async (e) => {
    const t = e.target.closest("[data-ev]");
    if (!t || !root() || !root().contains(t)) return;
    const d = t.dataset;
    switch (d.ev) {
      case "noop": return;
      case "engine": ev.engine = d.val; ev.confirming = false; renderRun(); loadPlan(); return;
      case "run":
        if (d.val === "live") { ev.confirming = true; renderPlan(); } else startRun("fake");
        return;
      case "confirm-live": if (ev.confirming) startRun("live"); return;
      case "cancel-confirm": ev.confirming = false; renderPlan(); return;
      case "cancel-job":
        try { ev.job = await api(U(`jobs/${enc(d.id)}/cancel`), { method: "POST" }); renderJob(); await refreshJob(); }
        catch (err) { toast(errText(err), "error"); }
        return;
      case "dismiss-job": ev.dismissed = d.id; renderJob(); return;
      case "open-run": openRun(d.id); return;
      case "back": backToList(); return;
      case "pick": {
        const i = ev.picks.indexOf(d.id);
        if (i >= 0) ev.picks.splice(i, 1); else { ev.picks.push(d.id); if (ev.picks.length > 2) ev.picks.shift(); }
        put("ev-runs", runsHtml());
        return;
      }
      case "compare": openCompare(); return;
      case "trend-engine": ev.trendEngine = d.val; loadTrend(); return;
      case "open-case": openCase(d.run, d.key); return;
      case "close-case": ev.caseOpen = null; renderCase(); return;
      case "filter-by":
        ev.res[d.dim] = d.val; ev.res.offset = 0;
        renderMain(); loadResults();
        { const el = document.getElementById("ev-results"); if (el) el.scrollIntoView({ block: "start", behavior: "smooth" }); }
        return;
      case "page": ev.res.offset = Math.max(0, ev.res.offset + PAGE * Number(d.dir)); loadResults(); return;
    }
  });

  document.addEventListener("change", (e) => {
    const t = e.target;
    if (!root() || !root().contains(t)) return;
    if (t.dataset.evp) { ev[t.dataset.evp] = t.value; ev.confirming = false; loadPlan(); return; }
    if (t.dataset.evr && t.dataset.evr !== "q") { ev.res[t.dataset.evr] = t.value; ev.res.offset = 0; loadResults(); }
  });

  let searchTimer = null;
  document.addEventListener("input", (e) => {
    const t = e.target;
    if (!root() || !root().contains(t) || t.dataset.evr !== "q") return;
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => { ev.res.q = t.value.trim(); ev.res.offset = 0; loadResults(); }, 300);
  });

  /* ---------- styles (injected once; existing CSS variables, so light and dark both work) ---------- */
  if (!document.getElementById("evals-style")) {
    const st = document.createElement("style");
    st.id = "evals-style";
    st.textContent = `
#evals-body{display:flex;flex-direction:column;gap:16px;min-width:0}
#evals-body > :empty,.ev-sec:empty{display:none}
#evals-body [hidden]{display:none}
.ev-sec{display:flex;flex-direction:column;gap:16px;min-width:0}
#ev-kpis .kpis{margin-bottom:0}
#evals-body .card{min-width:0}
.ev-pill-sub{opacity:.75;font-weight:400}
.pill[disabled]{opacity:.45;cursor:not-allowed}
.ev-filters{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(190px,100%),1fr));gap:12px;margin:14px 0}
.ev-plan{display:flex;flex-direction:column;gap:8px}
.ev-chips{display:flex;flex-wrap:wrap;gap:6px}
.ev-chip{display:inline-flex;gap:5px;align-items:center;padding:2px 9px;border-radius:999px;font-size:11.5px;background:var(--surface-subtle);border:1px solid var(--line);color:var(--ink-soft)}
.ev-chip.bad{background:var(--red-soft);color:var(--red);border-color:transparent}
.ev-confirm{margin-top:12px;padding:12px 14px;border-radius:var(--radius-sm);background:var(--amber-soft);border:1px solid var(--amber)}
.ev-confirm p{margin:6px 0 10px;color:var(--ink)}
.ev-bar{height:8px;min-width:60px;background:var(--line);border-radius:999px;overflow:hidden;flex:1}
.ev-bar.big{height:12px}
.ev-bar i{display:block;height:100%;border-radius:999px;background:var(--ink-faint);transition:width .4s ease}
.ev-bar.ok i{background:var(--green)}.ev-bar.warn i{background:var(--amber)}.ev-bar.bad i{background:var(--red)}.ev-bar.brand i{background:var(--brand)}
.ev-progress-meta{margin-top:10px;font-size:12.5px;color:var(--ink-soft);overflow-wrap:anywhere}
.ev-failed{border-color:var(--red)}
.ev-log{margin:10px 0 0;padding:10px 12px;border-radius:var(--radius-sm);background:var(--surface-subtle);border:1px solid var(--line);font:11.5px/1.5 var(--mono);white-space:pre-wrap;max-height:160px;overflow:auto}
.ev-click{cursor:pointer}
.ev-rate{display:flex;align-items:center;gap:8px;min-width:130px}.ev-rate-n{font-family:var(--mono);font-size:12px;min-width:46px}
.ev-scn{max-width:300px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.ev-headline{display:flex;align-items:center;gap:16px;flex-wrap:wrap}
.ev-big{font-family:var(--display);font-size:38px;font-weight:700;letter-spacing:-.03em;line-height:1}
.ev-big.ok{color:var(--green)}.ev-big.warn{color:var(--amber)}.ev-big.bad{color:var(--red)}
.ev-h3{margin:16px 0 8px;font-size:10.5px;font-weight:700;text-transform:uppercase;letter-spacing:.07em;color:var(--ink-faint)}
.ev-fails{display:flex;flex-direction:column;gap:8px}
.ev-fail{display:flex;flex-direction:column;gap:6px;width:100%;text-align:left;font:inherit;color:inherit;background:var(--paper);border:1px solid var(--line);border-left:3px solid var(--red);border-radius:var(--radius-sm);padding:10px 12px;cursor:pointer;overflow-wrap:anywhere}
.ev-fail.good{border-left-color:var(--green)}
.ev-fail:hover{border-color:var(--brand);border-left-color:var(--brand);background:var(--row-hover)}
.ev-fail-top{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
.ev-fail-scn{color:var(--ink)}
.ev-fail-why{padding:7px 10px;border-radius:var(--radius-sm);background:var(--red-soft);color:var(--red);font-size:12.5px;overflow-wrap:anywhere}
.ev-brk{display:grid;grid-template-columns:minmax(70px,120px) 1fr auto;gap:10px;align-items:center;width:100%;padding:6px 4px;border:0;background:none;font:inherit;color:inherit;text-align:left;border-bottom:1px solid var(--line)}
.ev-brk:last-child{border-bottom:0}
button.ev-brk{cursor:pointer;border-radius:var(--radius-sm)}button.ev-brk:hover{background:var(--row-hover)}
.ev-brk-k{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:12.5px}
.ev-brk-v{font-family:var(--mono);font-size:12px;white-space:nowrap}
.ev-chat{display:flex;flex-direction:column;gap:8px;max-height:460px;overflow:auto;padding:2px}
.ev-msg{max-width:min(640px,92%);padding:8px 12px;border-radius:12px;font-size:13px;overflow-wrap:anywhere;white-space:pre-wrap}
.ev-msg.caller{align-self:flex-start;background:var(--surface-subtle);border:1px solid var(--line)}
.ev-msg.agent{align-self:flex-end;background:var(--brand-soft);border:1px solid transparent}
.ev-who{display:block;font-size:10.5px;font-weight:700;text-transform:uppercase;letter-spacing:.06em;color:var(--ink-faint);margin-bottom:2px}
.ev-kvh{font-weight:600;font-size:12.5px;margin-top:8px}.ev-kvi{padding-left:12px}
.ev-warn{margin:0;padding-left:18px;color:var(--amber)}
.ev-chart{width:100%;height:auto;max-height:240px;display:block}
.ev-gl{stroke:var(--line);stroke-width:1}.ev-ax{fill:var(--ink-faint);font-size:10px}
.ev-line{fill:none;stroke:var(--brand);stroke-width:2;stroke-linecap:round;stroke-linejoin:round}
.ev-dot{stroke:var(--paper);stroke-width:1.5;cursor:pointer;fill:var(--ink-faint)}
.ev-dot.ok{fill:var(--green)}.ev-dot.warn{fill:var(--amber)}.ev-dot.bad{fill:var(--red)}
.ev-spark{display:block;overflow:visible}.ev-spark .ev-line{stroke-width:1.6}
@media (max-width:700px){.ev-brk{grid-template-columns:80px 1fr}.ev-brk-v{grid-column:1/-1}.ev-big{font-size:30px}}`;
    document.head.appendChild(st);
  }

  if (typeof VIEW_LOADERS !== "undefined") VIEW_LOADERS.evals = () => load();
  // A page opened straight at #/evals has already routed by the time this script runs.
  if (typeof state !== "undefined" && state.view === "evals") load();
})();
