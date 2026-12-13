/* Voice Footprint for Collections Voice (cv-footprint) and Offer Calls (of-footprint).
   Start a simulated outbound call to a campaign customer: the campaign's published agent
   talks, the operator plays the customer (typing, a scripted customer, or the microphone),
   and ending the call applies the campaign's outcome rule. Loaded after of-pages.js. */

VIEW_LOADERS["cv-footprint"] = VIEW_LOADERS["of-footprint"] = () => renderCvFootprint();

const fpOffers = () => cvKind() === "OFFERS";
const fpBody = () => { if (typeof syncOutboundSwitchers === "function") syncOutboundSwitchers(); return $(cvBodyId("footprint")); };
const fpCan = () => canFeature(`${cvPfx()}-footprint`, "place_calls");
const fpMoney = (p) => (p === null || p === undefined ? "" : money(p));

function fpState() {
  return (cv.fp ||= { campaignId: "", contactId: "", call: null, tools: [], result: null, busy: false });
}

async function renderCvFootprint() {
  const body = fpBody();
  if (!body) return;
  const fp = fpState();
  if (!body.querySelector(".fp-start")) body.innerHTML = skeleton("table", 4);
  try {
    const o = await api(`${cvApi()}/calls/overview`);
    fp.overview = o;
    if (fp.campaignId && !o.campaigns.some((c) => c.campaign_id === fp.campaignId)) fp.campaignId = "";
    if (!fp.campaignId && o.campaigns[0]) fp.campaignId = o.campaigns[0].campaign_id;
    fp.contacts = fp.campaignId ? (await api(`${cvApi()}/calls/campaigns/${fp.campaignId}/contacts`)).items : [];
    body.innerHTML = `${fpStartCard(o, fp)}<div id="fp-call">${fp.call ? fpCallHtml(fp) : ""}</div>${fpRecentCard(o)}`;
    if (fp.call) fpScrollFeeds();
  } catch (e) { body.innerHTML = errorCard(e, `${cvPfx()}-footprint`); }
}

function fpWhy(c) {
  if (fpOffers()) return [c.offer_type_label, c.amount_paise ? fpMoney(c.amount_paise) : "", c.offer_expiry ? `valid until ${shortDate(c.offer_expiry)}` : ""].filter(Boolean).join(" · ");
  return [c.dpd != null ? `${c.dpd} days past due` : "", c.bucket ? humanize(c.bucket) : "", c.overdue_paise ? `${fpMoney(c.overdue_paise)} overdue` : ""].filter(Boolean).join(" · ");
}

function fpQueueStatus(c) {
  if (c.status === "CALLBACK") return `<span class="badge warn">Callback due</span>${c.next_attempt_at ? `<div class="muted fp-sub">${shortDateTime(c.next_attempt_at)}</div>` : ""}`;
  return `<span class="badge">Queued</span>${c.next_attempt_at ? `<div class="muted fp-sub">next try ${shortDateTime(c.next_attempt_at)}</div>` : ""}`;
}

function fpQueueTable(fp, o, live) {
  const list = fp.contacts || [];
  if (!list.length) return emptyCta({ icon: "phone", title: "Nobody left to call", text: "Every customer in this campaign has reached a final outcome." });
  const can = fpCan();
  const btns = (c) => {
    if (c.blocked) return `<span class="fp-blocked">${esc(c.blocked)}</span>`;
    if (!can) return `<span class="muted">View only</span>`;
    const off = live || fp.busy ? "disabled" : "";
    return `<div class="btn-row fp-callbtns">
      <button class="btn btn-sm" data-fp-start="voice" data-contact="${esc(c.contact_id)}" ${off}>&#128222; Voice call</button>
      <button class="btn btn-secondary btn-sm" data-fp-start="app" data-contact="${esc(c.contact_id)}" ${off} title="Ring this customer's consumer app; they pick up and talk to the agent there">Ring app</button>
    </div>`;
  };
  return `<div class="table-wrap"><table class="data fp-queue">
    <thead><tr><th class="num">#</th><th>Customer</th><th>${fpOffers() ? "Offer" : "Why they are called"}</th><th>Queue status</th><th class="num">Attempts</th><th>Last outcome</th><th><span class="sr-only">Call</span></th></tr></thead>
    <tbody>${list.map((c, i) => `<tr class="${c.blocked ? "is-blocked" : ""} ${fp.call?.contact?.contact_id === c.contact_id ? "is-current" : ""}">
      <td class="num muted">${i + 1}</td>
      <td><strong>${esc(c.customer || "Customer")}</strong><div class="mono muted fp-sub">${c.mobile ? `<span class="fp-phone">${esc(c.mobile)}</span>` : ""}${esc(c.account_ref || "")}</div></td>
      <td>${esc(fpWhy(c))}</td>
      <td>${fpQueueStatus(c)}</td>
      <td class="num">${c.attempts}</td>
      <td>${esc(c.last_disposition || "—")}</td>
      <td>${btns(c)}</td></tr>`).join("")}</tbody></table></div>`;
}

function fpStartCard(o, fp) {
  const what = fpOffers() ? "offer" : "collections";
  if (!o.campaigns.length) {
    return `<div class="card fp-start">${emptyCta({ icon: "phone", title: "No campaign to call from",
      text: `Calls use a launched ${what} campaign and its published agent. Launch a campaign, then come back.`,
      cta: `<button class="btn btn-sm btn-secondary" data-go="${cvPfx()}-campaigns">Go to Campaigns</button>` })}</div>`;
  }
  const live = !!fp.call && !fp.result;
  const camp = o.campaigns.find((c) => c.campaign_id === fp.campaignId) || o.campaigns[0];
  const open = (o.open_calls || []).filter((x) => x.call_id !== fp.call?.call_id);
  const openHtml = open.length && !live ? `<div class="cv-banner warn">${open.length === 1 ? "A call is" : `${open.length} calls are`} still open from an earlier visit:
      ${open.map((x) => `<div class="fp-open"><span>${esc(x.customer || "Customer")} · ${esc(x.campaign || "")} · started ${shortDateTime(x.started_at)}${x.started_by ? ` by ${esc(x.started_by)}` : ""}</span>
        <button class="btn btn-secondary btn-sm" data-fp-resume="${esc(x.call_id)}">Resume</button></div>`).join("")}</div>` : "";
  const eligible = (fp.contacts || []).filter((c) => !c.blocked).length;
  const nextBtns = fpCan() && eligible && !live ? `<div class="btn-row">
      <button class="btn btn-sm" data-fp-start="voice" ${fp.busy ? "disabled" : ""}>${fp.busy && !fp.call ? "Dialling…" : "📞 Voice call next customer"}</button>
      <button class="btn btn-secondary btn-sm" data-fp-start="app" ${fp.busy ? "disabled" : ""}>Ring next customer's app</button>
    </div>` : "";
  return `<div class="card fp-start">${openHtml}
    <div class="card-head fp-queuehead"><div>
      <h2>Calling queue</h2>
      <p class="hint">Customers this campaign still has to call, in the dialler's order: callbacks due first, then priority. Pick anyone eligible and the campaign's published agent calls them. <strong>Ring app</strong> rings the customer's consumer app, where they pick up and talk to the agent; with Voice call or Typed call you play the customer. Telephony is simulated; promises, cases, callbacks and intents are written to the CMS, and the campaign's outcome rule runs when you end the call.</p></div>
      <span class="cv-tag sim">Simulated call</span></div>
    <div class="fp-pick">
      <div class="field"><label for="fp-campaign">Campaign</label>
        <select id="fp-campaign" ${live ? "disabled" : ""}>${o.campaigns.map((c) => `<option value="${esc(c.campaign_id)}" ${c.campaign_id === fp.campaignId ? "selected" : ""}>${esc(c.name)} · ${esc(humanize(c.status))}</option>`).join("")}</select></div>
      <div class="fp-camp-facts"><span><span class="k">Agent</span>${esc(camp.agent_name || "none")}${camp.agent_version_no ? ` v${camp.agent_version_no}` : ""}</span>
        ${camp.offer_type_label ? `<span><span class="k">Product</span>${esc(camp.offer_type_label)}</span>` : ""}
        <span><span class="k">In the queue</span>${(fp.contacts || []).length} · ${eligible} callable now</span></div>
      ${nextBtns}
    </div>
    ${live ? `<p class="hint fp-paused">You are on a call with ${esc(fp.call.contact.name || "a customer")}. End it to call someone else.</p>` : fpQueueTable(fp, o, live)}
  </div>`;
}

function fpLine(t) {
  if (t.speaker === "SYSTEM") return `<div class="fp-line sys">${esc(t.text)}</div>`;
  const who = t.speaker === "AGENT" ? "Agent" : (fpState().call?.ring_app ? "Customer" : "Customer (you)");
  return `<div class="fp-line ${t.speaker === "AGENT" ? "agent" : "cust"}"><span class="who">${who}</span>${esc(t.text)}</div>`;
}

function fpToolRow(t) {
  const r = t.result || {};
  const ok = r.ok !== false;
  const dry = r.dry_run ? " · dry run" : "";
  const note = r.message || r.error || r.status || r.intent || (r.ptp_date ? `${fpMoney(r.ptp_amount_paise)} by ${r.ptp_date}` : "")
    || (r.request_number ? `SR-${r.request_number}` : "") || (r.callback_at ? `callback ${r.callback_at}` : "");
  return `<div class="fp-tool ${ok ? "" : "bad"}"><code>${esc(t.tool)}</code><span>${ok ? "done" : "refused"}${dry}${note ? ` · ${esc(String(note).slice(0, 140))}` : ""}</span></div>`;
}

/* A call rung to the customer's consumer app: ringing, picked up (live), or how it ended. */
const FP_APP_STATE = {
  RINGING: "Ringing the customer's app", ANSWERED: "Picked up in the app · live",
  DECLINED: "Declined in the app", MISSED: "Not picked up", CANCELLED: "Cancelled before pick-up", ENDED: "Call ended",
};

function fpAppSide(fp) {
  const c = fp.call, k = c.contact, a = c.app_call || {};
  const ringing = a.status === "RINGING";
  return `<div class="fp-label">On the customer's app</div>
    <div class="fp-help fp-app">
      <p class="fp-app-state ${ringing ? "ringing" : a.status === "ANSWERED" ? "live" : ""}" role="status">
        <span class="dot" aria-hidden="true"></span>${esc(FP_APP_STATE[a.status] || a.status || "")}${ringing && a.ring_seconds_left ? ` · ${a.ring_seconds_left}s` : ""}</p>
      ${ringing ? `<p>The call is ringing in the consumer app. To answer it yourself, open the app, sign in with <strong class="mono">${esc(k.mobile || "the customer's mobile")}</strong> and press Pick up.</p>
        <a class="btn btn-secondary btn-sm" href="/app/#/home" target="_blank" rel="noopener">Open the consumer app</a>`
        : a.status === "ANSWERED" ? `<p>The customer is talking to the agent in the app. Their words and the agent's appear here as the call goes on.</p>` : ""}
    </div>`;
}

function fpCallHtml(fp) {
  const c = fp.call;
  if (c.ring_app) return fpAppCallHtml(fp);
  const k = c.contact;
  const ended = !!fp.result || c.status === "ENDED";
  const facts = fpOffers()
    ? [k.offer_type_label, k.amount_paise ? fpMoney(k.amount_paise) : "", k.offer_expiry ? `valid until ${shortDate(k.offer_expiry)}` : ""]
    : [k.dpd != null ? `${k.dpd} days past due` : "", k.bucket ? humanize(k.bucket) : "", k.overdue_paise ? `${fpMoney(k.overdue_paise)} overdue` : ""];
  const script = (c.scripts || []).find((s) => s.code === fp.script) || (c.scripts || [])[0];
  const next = script ? script.lines[fp.scriptStep || 0] : null;
  const manual = (fp.overview?.manual_dispositions || []);
  return `<div class="card fp-call ${ended ? "is-ended" : ""}">
    <div class="card-head fp-callhead"><div>
      <h2>${ended ? "Call ended" : "On call"} · ${esc(k.name || "Customer")} <span class="mono muted">${k.mobile ? `${esc(k.mobile)} · ` : ""}${esc(k.account_ref)}</span></h2>
      <p class="hint">${esc(c.campaign.name)} · ${esc(c.agent.name || "Agent")} v${c.agent.version_no || "?"} · ${esc(facts.filter(Boolean).join(" · "))}</p>
      ${fp.voice && !ended ? `<span class="fp-voice ${fp.voiceWarn ? "warn" : ""}" id="fp-voice-status" role="status">${esc(fp.voiceStatus || "Connecting the call…")}</span>` : ""}</div>
      ${ended ? "" : `<div class="btn-row">
        ${fp.voice && fp.mic ? `<button class="btn btn-secondary btn-sm" data-fp-mute="1">${fp.muted ? "Unmute microphone" : "Mute microphone"}</button>`
          : fp.voice ? "" : fp.overview?.voice_available ? `<button class="btn btn-secondary btn-sm" data-fp-voice="1" ${fp.busy ? "disabled" : ""}>Continue by voice</button>` : ""}
        <select id="fp-outcome" aria-label="How the call ended"><option value="">Outcome from the conversation</option>${manual.map((d) => `<option value="${esc(d.code)}">${esc(d.label)} (no conversation)</option>`).join("")}</select>
        <button class="btn btn-danger btn-sm" data-fp-end="1" ${fp.busy ? "disabled" : ""}>End call</button></div>`}</div>
    ${fp.result ? `<div class="cv-banner ${fp.result.disposition && /PTP|ACCEPTED|CALLBACK|DEFERRED/.test(fp.result.disposition) ? "ok" : ""}">
        <strong>${esc(fp.result.disposition_label || fp.result.disposition)}</strong>${fp.result.action_status ? ` · ${esc(fp.result.action_status)}` : ""}${fp.result.next_action ? ` · next: ${esc(fp.result.next_action)}` : ""}
        <div class="btn-row" style="margin-top:8px"><button class="btn btn-sm" data-fp-again="1">Start another call</button>
          ${c.session_id ? `<button class="btn btn-secondary btn-sm" data-cvs-open="${esc(c.session_id)}">Open the session</button>` : ""}
          <button class="btn btn-quiet btn-sm" data-cv-monitor="${esc(c.campaign.campaign_id)}">Campaign monitoring</button></div></div>` : ""}
    <div class="fp-grid">
      <div>
        <div class="fp-label">Conversation</div>
        <div class="fp-feed" id="fp-feed" aria-live="polite">${(c.transcript || []).map(fpLine).join("")}${fp.busy && fp.call && !ended ? `<div class="fp-line sys">The agent is replying…</div>` : ""}</div>
        ${ended ? "" : `<form class="fp-say">
          <input id="fp-text" name="text" autocomplete="off" maxlength="1000" placeholder="${fp.voice ? "Speak, or type what the customer says…" : "Type what the customer says…"}" ${fp.busy ? "disabled" : ""}/>
          <button class="btn btn-sm" type="submit" ${fp.busy ? "disabled" : ""}>Say</button></form>`}
      </div>
      <div>
        ${ended ? "" : `<div class="fp-label">You are the customer</div>
        <div class="fp-help">
          <p>To pass verification, say: <q>Yes, speaking. I'm ${esc(k.name || "…")}, my registered mobile ends in ${esc(k.mobile_last4 || "…")}.</q></p>
          ${(c.scripts || []).length ? `<div class="field"><label for="fp-script">Or let a scripted customer answer</label>
            <select id="fp-script" ${fp.busy ? "disabled" : ""}>${c.scripts.map((s) => `<option value="${esc(s.code)}" ${script && s.code === script.code ? "selected" : ""}>${esc(s.label)}</option>`).join("")}</select></div>
          <div class="btn-row">${next ? `<button class="btn btn-secondary btn-sm" data-fp-next="1" ${fp.busy ? "disabled" : ""}>Say the next line</button>` : `<span class="hint">This script has no more lines.</span>`}
            <button class="btn btn-quiet btn-sm" data-fp-play="1" ${fp.busy || fp.voice || !next ? "disabled" : ""}>Play the rest of the call</button></div>
          ${next ? `<p class="hint">Next line: <q>${esc(next)}</q></p>` : ""}` : ""}
        </div>`}
        <div class="fp-label">Agent tool calls</div>
        <div class="fp-tools" id="fp-tools">${fp.tools.length ? fp.tools.map(fpToolRow).join("") : `<p class="hint">Tools the agent calls (looking up the offer, recording a promise, booking a callback…) appear here.</p>`}</div>
      </div>
    </div></div>`;
}

function fpAppCallHtml(fp) {
  const c = fp.call, k = c.contact, a = c.app_call || {};
  const ended = !!fp.result || c.status === "ENDED";
  const facts = fpOffers()
    ? [k.offer_type_label, k.amount_paise ? fpMoney(k.amount_paise) : "", k.offer_expiry ? `valid until ${shortDate(k.offer_expiry)}` : ""]
    : [k.dpd != null ? `${k.dpd} days past due` : "", k.bucket ? humanize(k.bucket) : "", k.overdue_paise ? `${fpMoney(k.overdue_paise)} overdue` : ""];
  const tools = (c.live_tools || []).map((t) => ({ tool: t.tool, result: { ...(t.result || {}), ok: t.status === "OK", message: t.status === "OK" ? undefined : humanize(t.error_code || t.status) } }));
  const r = fp.result;
  return `<div class="card fp-call ${ended ? "is-ended" : ""}">
    <div class="card-head fp-callhead"><div>
      <h2>${ended ? "Call ended" : a.status === "RINGING" ? "Ringing" : "On call"} · ${esc(k.name || "Customer")} <span class="mono muted">${k.mobile ? `${esc(k.mobile)} · ` : ""}${esc(k.account_ref)}</span></h2>
      <p class="hint">${esc(c.campaign.name)} · ${esc(c.agent.name || "Agent")} v${c.agent.version_no || "?"} · ${esc(facts.filter(Boolean).join(" · "))} · rung to the consumer app</p></div>
      ${ended ? "" : `<div class="btn-row"><button class="btn btn-danger btn-sm" data-fp-end="1" ${fp.busy ? "disabled" : ""}>${a.status === "RINGING" ? "Cancel call" : "End call"}</button></div>`}</div>
    ${r ? `<div class="cv-banner ${r.disposition && /PTP|ACCEPTED|CALLBACK|DEFERRED/.test(r.disposition) ? "ok" : ""}">
        <strong>${esc(r.disposition_label || r.disposition)}</strong>${a.status && !["ENDED", "ANSWERED"].includes(a.status) ? ` · ${esc(FP_APP_STATE[a.status] || "")}` : ""}${r.action_status ? ` · ${esc(r.action_status)}` : ""}${r.next_action ? ` · next: ${esc(r.next_action)}` : ""}
        <div class="btn-row" style="margin-top:8px"><button class="btn btn-sm" data-fp-again="1">Start another call</button>
          ${c.session_id ? `<button class="btn btn-secondary btn-sm" data-cvs-open="${esc(c.session_id)}">Open the session</button>` : ""}
          <button class="btn btn-quiet btn-sm" data-cv-monitor="${esc(c.campaign.campaign_id)}">Campaign monitoring</button></div></div>` : ""}
    <div class="fp-grid">
      <div>
        <div class="fp-label">Conversation</div>
        <div class="fp-feed" id="fp-feed" aria-live="polite">${(c.transcript || []).map(fpLine).join("") || `<p class="hint">${a.status === "RINGING" ? "Waiting for the customer to pick up." : ended ? "No conversation took place." : "The agent is opening the call…"}</p>`}</div>
      </div>
      <div>
        ${fpAppSide(fp)}
        <div class="fp-label">Agent tool calls</div>
        <div class="fp-tools" id="fp-tools">${tools.length ? tools.map(fpToolRow).join("") : `<p class="hint">Tools the agent calls appear here.</p>`}</div>
      </div>
    </div></div>`;
}

/* Follow a call rung to the app: ringing, then the live transcript, then the outcome. */
function fpWatchApp() {
  const fp = fpState();
  clearInterval(fp.appWatch);
  const callId = fp.call?.call_id;
  if (!callId) return;
  const view = state.view;
  fp.appWatch = setInterval(async () => {
    const cur = fpState();
    if (state.view !== view || cur.call?.call_id !== callId) { clearInterval(cur.appWatch); return; }
    const c = await api(`${cvApi()}/calls/${callId}`).catch(() => null);
    if (!c || cur.call?.call_id !== callId) return;
    // The call is marked ended a moment before its outcome is written: wait (briefly) for the outcome.
    const waiting = c.status === "ENDED" && !c.result && (cur.appWaits = (cur.appWaits || 0) + 1) < 6;
    const done = c.status === "ENDED" && !waiting;
    cur.call = c;
    if (done) {
      cur.appWaits = 0;
      clearInterval(cur.appWatch);
      cur.result = c.result || { disposition_label: FP_APP_STATE[c.app_call?.status] || "Call ended" };
      const keep = cur.call;
      await renderCvFootprint();
      cur.call = keep;
    }
    fpRerenderCall();
  }, 2000);
}

function fpRecentCard(o) {
  return `<p class="hint fp-sessions-link">${o.total_calls ? `${o.total_calls} call${o.total_calls === 1 ? "" : "s"} placed here so far.` : "No calls placed here yet."}
    Every call, from here or from the dialler, is in <a href="#/${cvPfx()}-sessions" data-go="${cvPfx()}-sessions">Sessions</a> with its transcript, actions and outcome.</p>`;
}

function fpRerenderCall() {
  const host = document.querySelector(`#view-${state.view} #fp-call`);
  const fp = fpState();
  if (host) host.innerHTML = fp.call ? fpCallHtml(fp) : "";
  const start = document.querySelector(`#view-${state.view} .fp-start`);
  if (start && fp.overview) start.outerHTML = fpStartCard(fp.overview, fp);
  fpScrollFeeds();
}

function fpScrollFeeds() {
  const f = cvq("#fp-feed");
  if (f) f.scrollTop = f.scrollHeight;
}

async function fpSay(text) {
  const fp = fpState();
  if (!fp.call || fp.result || !text.trim()) return null;
  if (fp.voice && fp.ws?.readyState === WebSocket.OPEN) {
    fp.call.transcript.push({ speaker: "CUSTOMER", text });
    fp.ws.send(JSON.stringify({ type: "text", text }));
    fpRerenderCall();
    return null;
  }
  fp.call.transcript.push({ speaker: "CUSTOMER", text });
  fp.busy = true;
  fpRerenderCall();
  try {
    const r = await api(`${cvApi()}/calls/${fp.call.call_id}/turn`, { method: "POST", body: { session_id: fp.call.session_id, text } });
    fp.call.transcript.push({ speaker: "AGENT", text: r.reply });
    fp.tools.push(...(r.tools || []));
    if (r.suggest_end) toast("The agent has recorded an outcome. End the call when you are ready.", "ok");
    return r;
  } catch (e) {
    cvFail(e);
    return null;
  } finally {
    fp.busy = false;
    fpRerenderCall();
    cvq("#fp-text")?.focus();
  }
}

async function fpStart(voice, ringApp = false) {
  const fp = fpState();
  fp.busy = true; fp.result = null; fp.tools = []; fp.call = null; fp.scriptStep = 0;
  if (voice) fpWarmSpeaker(fp);           // inside the click, so the browser lets audio play
  fpRerenderCall();
  try {
    const c = await api(`${cvApi()}/calls`, { method: "POST", body: { campaign_id: fp.campaignId, contact_id: fp.contactId || null, voice: !!voice, ring_app: !!ringApp } });
    fp.call = c;
    fp.tools = c.tools || [];
    fp.script = (c.scripts || [])[0]?.code;
  } catch (e) { cvFail(e); }
  fp.busy = false;
  fpRerenderCall();
  if (ringApp && fp.call) return fpWatchApp();
  if (voice && fp.call) return fpStartVoice();
  cvq("#fp-text")?.focus();
}

async function fpEnd() {
  const fp = fpState();
  if (!fp.call) return;
  if (fp.call.ring_app) {
    fp.busy = true;
    fpRerenderCall();
    try {
      const r = await api(`${cvApi()}/calls/${fp.call.call_id}/end`, { method: "POST", body: {} });
      const full = await api(`${cvApi()}/calls/${fp.call.call_id}`).catch(() => null);
      if (full) fp.call = full;
      fp.result = full?.result || r;
      fp.call.status = "ENDED";
      clearInterval(fp.appWatch);
    } catch (e) { cvFail(e); }
    fp.busy = false;
    const keep = fp.call;
    await renderCvFootprint();
    fp.call = keep;
    return fpRerenderCall();
  }
  const disposition = cvq("#fp-outcome")?.value || null;
  fp.busy = true;
  fpRerenderCall();
  await fpStopVoice();                    // let the bridge save the last words before scoring the call
  if (!fp.call.session_id) {
    fp.busy = false;
    fp.call = null;
    toast("The call never connected, so nothing was recorded.", "error");
    return renderCvFootprint();
  }
  try {
    fp.result = await api(`${cvApi()}/calls/${fp.call.call_id}/end`, { method: "POST", body: { session_id: fp.call.session_id, disposition } });
    const full = await api(`${cvApi()}/calls/${fp.call.call_id}`).catch(() => null);
    if (full) fp.call.transcript = full.transcript;
    fp.call.status = "ENDED";
  } catch (e) { cvFail(e); }
  fp.busy = false;
  const keep = fp.call;
  await renderCvFootprint();
  fp.call = keep;
  fpRerenderCall();
}

/* ---- live voice: the same Gemini Live bridge as inbound calls, opened for this campaign call ---- */
function fpPcm16kBase64(float32, rate) {
  const ratio = rate / 16000, n = Math.max(1, Math.floor(float32.length / ratio));
  const view = new DataView(new ArrayBuffer(n * 2));
  for (let i = 0; i < n; i++) {
    const s = Math.max(-1, Math.min(1, float32[Math.min(float32.length - 1, Math.floor(i * ratio))]));
    view.setInt16(i * 2, s < 0 ? s * 0x8000 : s * 0x7fff, true);
  }
  let bin = "";
  const bytes = new Uint8Array(view.buffer);
  for (let i = 0; i < bytes.length; i++) bin += String.fromCharCode(bytes[i]);
  return btoa(bin);
}

function fpWarmSpeaker(fp) {
  try {
    const Ctx = window.AudioContext || window.webkitAudioContext;
    fp.play ||= new Ctx({ sampleRate: 24000 });
    if (fp.play.state === "suspended") fp.play.resume().catch(() => {});
    fp.playAt = fp.play.currentTime;
  } catch (_) { /* no audio output: the transcript still shows every word */ }
}

function fpPlay(fp, b64) {
  if (!fp.play) fpWarmSpeaker(fp);
  if (!fp.play) return;
  const bin = atob(b64), n = Math.floor(bin.length / 2);
  if (!n) return;
  const buf = fp.play.createBuffer(1, n, 24000), ch = buf.getChannelData(0);
  for (let i = 0; i < n; i++) {
    const v = (bin.charCodeAt(i * 2) | (bin.charCodeAt(i * 2 + 1) << 8));
    ch[i] = (v >= 0x8000 ? v - 0x10000 : v) / 0x8000;
  }
  const src = fp.play.createBufferSource();
  src.buffer = buf; src.connect(fp.play.destination);
  fp.playAt = Math.max(fp.playAt || 0, fp.play.currentTime);
  src.start(fp.playAt);
  fp.playAt += buf.duration;
  (fp.sources ||= []).push(src);
  src.onended = () => { fp.sources = (fp.sources || []).filter((x) => x !== src); };
}

function fpFlushSpeaker(fp) {
  (fp.sources || []).forEach((x) => { try { x.stop(); } catch (_) {} });
  fp.sources = [];
  if (fp.play) fp.playAt = fp.play.currentTime;
}

function fpVoiceStatus(text, warn = false) {
  const fp = fpState();
  fp.voiceStatus = text;
  fp.voiceWarn = warn;
  const el = cvq("#fp-voice-status");
  if (el) { el.textContent = text; el.classList.toggle("warn", warn); }
}

async function fpStartMic(fp, ws) {
  if (!navigator.mediaDevices?.getUserMedia) {
    fpVoiceStatus("Microphone not available in this browser · type instead", true);
    return;
  }
  try {
    fp.mic = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
    const Ctx = window.AudioContext || window.webkitAudioContext;
    fp.rec = new Ctx();
    if (fp.rec.state === "suspended") await fp.rec.resume().catch(() => {});
    const srcNode = fp.rec.createMediaStreamSource(fp.mic);
    fp.proc = fp.rec.createScriptProcessor(4096, 1, 1);
    fp.proc.onaudioprocess = (ev) => {
      if (fp.muted || ws.readyState !== WebSocket.OPEN) return;
      ws.send(JSON.stringify({ type: "audio", data: fpPcm16kBase64(ev.inputBuffer.getChannelData(0), fp.rec.sampleRate) }));
    };
    srcNode.connect(fp.proc);
    fp.proc.connect(fp.rec.destination);
    fpVoiceStatus("Live · listening to your microphone");
    fpRerenderCall();
  } catch (err) {
    fpVoiceStatus(`Microphone blocked (${err.name || err.message}) · allow it in the browser, or type instead`, true);
    fpRerenderCall();
  }
}

function fpStartVoice() {
  const fp = fpState();
  const c = fp.call;
  if (!c || fp.voice) return;
  fpWarmSpeaker(fp);
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  const q = new URLSearchParams({ mode: c.mode, task_id: c.call_id, actor: currentActor() });
  if (c.session_id) q.set("session_id", c.session_id);   // a typed call continues by voice
  const ws = new WebSocket(`${proto}//${location.host}/api/cms/v1/unhold/live/${encodeURIComponent(c.account_id)}?${q}`);
  Object.assign(fp, { ws, voice: true, muted: false, inDraft: "", outDraft: "", voiceStatus: "Connecting the call…", voiceWarn: false });
  ws.onopen = () => fpStartMic(fp, ws);
  ws.onmessage = (ev) => {
    let m; try { m = JSON.parse(ev.data); } catch (_) { return; }
    if (m.type === "audio" && m.data) return fpPlay(fp, m.data);
    if (m.type === "interrupted") return fpFlushSpeaker(fp);
    if (m.type === "session") {
      c.session_id = m.session_id;
      if (m.engine !== "gemini_live") fpVoiceStatus("Connected without live audio (no Gemini key) · type instead", true);
      return;
    }
    if (m.type === "input_transcript" && m.text) { fp.inDraft += m.text; if (!m.finished) return; c.transcript.push({ speaker: "CUSTOMER", text: fp.inDraft.trim() }); fp.inDraft = ""; }
    else if (m.type === "output_transcript") { if (m.text) fp.outDraft += m.text; if (!m.finished || !fp.outDraft.trim()) return; c.transcript.push({ speaker: "AGENT", text: fp.outDraft.trim() }); fp.outDraft = ""; }
    else if (m.type === "turn_complete") {
      if (!fp.inDraft.trim() && !fp.outDraft.trim()) return;
      if (fp.inDraft.trim()) c.transcript.push({ speaker: "CUSTOMER", text: fp.inDraft.trim() });
      if (fp.outDraft.trim()) c.transcript.push({ speaker: "AGENT", text: fp.outDraft.trim() });
      fp.inDraft = ""; fp.outDraft = "";
    }
    else if (m.type === "text" && m.text) c.transcript.push({ speaker: "AGENT", text: m.text });
    else if (m.type === "tool") fp.tools.push({ tool: m.name, result: m.result });
    else if (m.type === "error") c.transcript.push({ speaker: "SYSTEM", text: m.message || "The voice connection failed." });
    else return;
    fpRerenderCall();
  };
  ws.onclose = (ev) => {
    const wasLive = fp.ws === ws;
    fpReleaseVoice(fp);
    if (wasLive && !fp.result && !fp.closing) {
      c.transcript.push({ speaker: "SYSTEM", text: `The voice connection closed${ev.code && ev.code !== 1000 ? ` (code ${ev.code})` : ""}. You can keep typing or end the call.` });
      fpRerenderCall();
    }
  };
  fpRerenderCall();
}

function fpReleaseVoice(fp) {
  try { fp.proc?.disconnect(); fp.rec?.close(); } catch (_) {}
  fp.mic?.getTracks().forEach((t) => t.stop());
  fpFlushSpeaker(fp);
  fp.ws = fp.mic = fp.rec = fp.proc = null;
  fp.voice = false;
}

function fpStopVoice() {
  const fp = fpState();
  const ws = fp.ws;
  if (!ws) { fpReleaseVoice(fp); return Promise.resolve(); }
  fp.closing = true;
  return new Promise((done) => {
    const finish = () => { fp.closing = false; fpReleaseVoice(fp); done(); };
    const timer = setTimeout(finish, 3000);
    ws.addEventListener("close", () => { clearTimeout(timer); setTimeout(finish, 400); }, { once: true });
    try {
      if (ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: "close" }));
      ws.close();
    } catch (_) { clearTimeout(timer); finish(); }
  });
}

document.addEventListener("change", async (e) => {
  if (!String(state.view).endsWith("-footprint")) return;
  const fp = fpState();
  if (e.target.id === "fp-campaign") { fp.campaignId = e.target.value; fp.contactId = ""; fp.call = null; fp.result = null; return renderCvFootprint(); }
  if (e.target.id === "fp-script") { fp.script = e.target.value; fp.scriptStep = 0; return fpRerenderCall(); }
});

document.addEventListener("submit", (e) => {
  if (!e.target.matches("form.fp-say")) return;
  e.preventDefault();
  const inp = e.target.querySelector("#fp-text");
  const text = inp.value;
  inp.value = "";
  fpSay(text);
});

document.addEventListener("click", async (e) => {
  if (!String(state.view).endsWith("-footprint")) return;
  const t = e.target;
  const fp = fpState();
  const ringBtn = t.closest("[data-fp-ring-account]");
  if (ringBtn) {
    try {
      const isOff = fpOffers();
      const res = await api(`${CMS}/unhold/outbound/ring`, {
        method: "POST",
        body: {
          account_id: ringBtn.dataset.fpRingAccount,
          offer_id: ringBtn.dataset.fpRingOffer || null,
          mode: isOff ? "OFFER_INTIMATION" : "OUTBOUND_COLLECTIONS_OTS",
          caller_label: isOff ? "Sunrise Bank · Pre-Approved Offers" : "Sunrise Bank · Collections",
          campaign_title: isOff ? "Pre-Approved Offer Call" : "Collections & Repayment Support",
        },
      });
      toast(`Ringing ${res.ring?.customer_name || ringBtn.dataset.fpRingName || "customer"} on Consumer App (${res.ring?.mobile || ""})!`, "ok");
    } catch (err) { toast(err.message, "error"); }
    return;
  }
  const st = t.closest("[data-fp-start]");
  if (st) { fp.contactId = st.dataset.contact || ""; return fpStart(st.dataset.fpStart === "voice", st.dataset.fpStart === "app"); }
  if (t.closest("[data-fp-mute]")) { fp.muted = !fp.muted; fpVoiceStatus(fp.muted ? "Live · microphone muted" : "Live · listening to your microphone"); return fpRerenderCall(); }
  if (t.closest("[data-fp-end]")) return fpEnd();
  if (t.closest("[data-fp-voice]")) return fpStartVoice();
  const resume = t.closest("[data-fp-resume]");
  if (resume) {
    try {
      const c = await api(`${cvApi()}/calls/${resume.dataset.fpResume}`);
      Object.assign(fp, { call: c, result: null, tools: [], scriptStep: 0, script: (c.scripts || [])[0]?.code, campaignId: c.campaign.campaign_id });
      if (c.ring_app && c.status !== "ENDED") fpWatchApp();
      return renderCvFootprint();
    } catch (err) { return cvFail(err); }
  }
  if (t.closest("[data-fp-again]")) { clearInterval(fp.appWatch); fp.call = null; fp.result = null; fp.tools = []; fp.contactId = ""; return renderCvFootprint(); }
  const script = () => (fp.call?.scripts || []).find((s) => s.code === fp.script) || (fp.call?.scripts || [])[0];
  if (t.closest("[data-fp-next]")) {
    const s = script(); const line = s?.lines[fp.scriptStep || 0];
    if (line) { fp.scriptStep = (fp.scriptStep || 0) + 1; await fpSay(line); }
    return;
  }
  if (t.closest("[data-fp-play]")) {
    const s = script();
    while (s && (fp.scriptStep || 0) < s.lines.length && fp.call && !fp.result) {
      const line = s.lines[fp.scriptStep || 0];
      fp.scriptStep = (fp.scriptStep || 0) + 1;
      const r = await fpSay(line);
      if (!r || r.suggest_end) break;
    }
  }
});
