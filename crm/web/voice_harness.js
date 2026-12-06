/* Voice call (harness): the browser half of the inbound voice layer.
 *
 * Talks to the turn-based voice harness over WS /api/cms/v1/unhold/voice. Two speech modes:
 *   - Browser speech: Web Speech API for hearing (stt=browser) and speechSynthesis for speaking (tts=browser).
 *   - Server speech: microphone -> AudioWorklet -> 16 kHz PCM16 -> energy VAD -> binary frames (stt=server);
 *     the server streams PCM16 audio back, played gaplessly with Web Audio (tts=server).
 * Both modes support barge-in (the caller talks over the agent: playback stops, `interrupt` is sent).
 *
 * The first half of this file is pure logic (resampler, VAD, utterance gate, voice picker, protocol
 * planner) exposed as window.VoiceHarnessLogic so crm/web/tests/voice_harness_test.html can test it.
 * The second half is the panel that mounts into #vh-root (inside the Google ADK console card on
 * the Voice Agents page). It shares that card's account and language selectors.
 */
(function (root) {
  "use strict";

  /* ====================================================================
   * Pure logic
   * ==================================================================== */

  const TARGET_RATE = 16000;

  function floatToPcm16(f32) {
    const out = new Int16Array(f32.length);
    for (let i = 0; i < f32.length; i++) {
      const s = Math.max(-1, Math.min(1, f32[i]));
      out[i] = s < 0 ? Math.round(s * 0x8000) : Math.round(s * 0x7fff);
    }
    return out;
  }

  function pcm16ToFloat(i16) {
    const out = new Float32Array(i16.length);
    for (let i = 0; i < i16.length; i++) out[i] = i16[i] / 32768;
    return out;
  }

  function rmsOf(f32) {
    if (!f32.length) return 0;
    let sum = 0;
    for (let i = 0; i < f32.length; i++) sum += f32[i] * f32[i];
    return Math.sqrt(sum / f32.length);
  }

  /* Streaming resampler to 16 kHz mono. Each output sample is the average of the input
     samples it covers (a box filter, so it also low-passes when downsampling 44.1/48 kHz). */
  class Resampler {
    constructor(inRate, outRate = TARGET_RATE) {
      this.ratio = inRate / outRate;
      this.buf = new Float32Array(0);
      this.pos = 0;
    }

    push(input) {
      if (this.ratio === 1) return Float32Array.from(input);
      const buf = new Float32Array(this.buf.length + input.length);
      buf.set(this.buf, 0);
      buf.set(input, this.buf.length);
      const out = [];
      let pos = this.pos;
      const r = this.ratio;
      while (pos + r <= buf.length + 1e-9) {
        const end = pos + r;
        let sum = 0;
        const i0 = Math.floor(pos);
        const i1 = Math.min(buf.length, Math.ceil(end));
        for (let i = i0; i < i1; i++) {
          const w = Math.min(i + 1, end) - Math.max(i, pos);
          if (w > 0) sum += buf[i] * w;
        }
        out.push(sum / r);
        pos = end;
      }
      const drop = Math.min(buf.length, Math.floor(pos));
      this.buf = buf.slice(drop);
      this.pos = pos - drop;
      return Float32Array.from(out);
    }
  }

  /* Energy-based voice activity detector with an adaptive noise floor. process(rms, ms) returns
     "start" after startMs of sustained speech, "end" after endMs of silence, otherwise null. */
  class Vad {
    constructor(opts = {}) {
      this.startMs = opts.startMs ?? 300;
      this.endMs = opts.endMs ?? 800;
      this.minThreshold = opts.minThreshold ?? 0.012;
      this.snr = opts.snr ?? 3;
      this.maxUtteranceMs = opts.maxUtteranceMs ?? 30000;
      this.gapToleranceMs = opts.gapToleranceMs ?? 100;
      this.noise = opts.noiseInit ?? 0.004;
      this.speaking = false;
      this.run = 0;
      this.gap = 0;
      this.silence = 0;
      this.len = 0;
    }

    get threshold() { return Math.max(this.minThreshold, this.noise * this.snr); }

    reset() { this.speaking = false; this.run = 0; this.gap = 0; this.silence = 0; this.len = 0; }

    process(rms, ms) {
      const isSpeech = rms > this.threshold;
      if (!this.speaking) {
        if (isSpeech) {
          this.run += ms + this.gap;
          this.gap = 0;
          if (this.run >= this.startMs) {
            this.speaking = true;
            this.silence = 0;
            this.len = this.run;
            return "start";
          }
        } else {
          if (this.run > 0) {
            this.gap += ms;
            if (this.gap > this.gapToleranceMs) { this.run = 0; this.gap = 0; }
          }
          // adapt: fall quickly, rise slowly, so a steady hum becomes the floor
          const a = rms < this.noise ? 0.2 : 0.05;
          this.noise = Math.min(0.05, Math.max(0.0005, this.noise + (rms - this.noise) * a));
        }
        return null;
      }
      this.len += ms;
      if (isSpeech) this.silence = 0; else this.silence += ms;
      if (this.silence >= this.endMs || this.len >= this.maxUtteranceMs) {
        this.speaking = false;
        this.run = 0; this.gap = 0; this.silence = 0; this.len = 0;
        return "end";
      }
      return null;
    }
  }

  /* VAD plus a pre-roll ring buffer. push(pcm16, rms, ms) returns actions:
     {type:"start"}, {type:"audio", pcm}, {type:"end"}. Frames outside an utterance are held in
     the ring (about startMs + prerollMs) and flushed on "start", so the opening syllable is not lost. */
  class UtteranceGate {
    constructor(opts = {}) {
      this.vad = new Vad(opts);
      this.prerollMs = opts.prerollMs ?? 200;
      this.keepMs = this.vad.startMs + this.prerollMs;
      this.ring = [];
      this.ringMs = 0;
    }

    get speaking() { return this.vad.speaking; }

    reset() { this.vad.reset(); this.ring = []; this.ringMs = 0; }

    push(pcm, rms, ms) {
      const ev = this.vad.process(rms, ms);
      if (ev === "start") {
        this.ring.push({ pcm, ms });
        const actions = [{ type: "start" }, ...this.ring.map((f) => ({ type: "audio", pcm: f.pcm }))];
        this.ring = [];
        this.ringMs = 0;
        return actions;
      }
      if (ev === "end") return [{ type: "audio", pcm }, { type: "end" }];
      if (this.vad.speaking) return [{ type: "audio", pcm }];
      this.ring.push({ pcm, ms });
      this.ringMs += ms;
      while (this.ring.length > 1 && this.ringMs > this.keepMs) {
        this.ringMs -= this.ring.shift().ms;
      }
      return [];
    }
  }

  /* Console language code -> BCP-47 tag for the recogniser / speech synthesis. */
  const RECOG_LANG = {
    "": "en-IN", en: "en-IN", "en-IN": "en-IN", hi: "hi-IN", "hi-IN": "hi-IN", hinglish: "en-IN",
    pa: "pa-IN", bgc: "hi-IN", mr: "mr-IN", bn: "bn-IN", ta: "ta-IN", kn: "kn-IN", te: "te-IN",
  };

  function recogLang(code) { return RECOG_LANG[code || ""] || "en-IN"; }

  /* The `language` carried by an utterance message: en-IN | hi-IN | hinglish (the other Indian
     languages go as their BCP-47 tag). With no language chosen the caller is assumed to speak English. */
  function utteranceLang(code) { return code === "hinglish" ? "hinglish" : recogLang(code); }

  const MALE_HINTS = ["male", "david", "mark", "james", "george", "daniel", "alex", "fred", "rishi",
    "hemant", "ravi", "prabhat", "aaron", "thomas", "oliver", "arthur", "ryan", "christopher", "eric",
    "brian", "matthew", "sunil", "madhur", "kabir", "rohan", "guy", "gordon", "lee", "rishabh", "arjun"];
  const FEMALE_HINTS = ["female", "woman", "zira", "samantha", "susan", "hazel", "heera", "kalpana",
    "lekha", "veena", "priya", "neerja", "swara", "aditi", "kajal", "karen", "moira", "tessa", "fiona",
    "victoria", "allison", "ava", "serena", "kanya", "siri", "sangeeta", "raveena", "google हिन्दी",
    "google hindi", "google us english"];

  function voiceIsFemale(v) {
    const n = (v.name || "").toLowerCase();
    return FEMALE_HINTS.some((h) => n.includes(h));
  }

  function voiceIsMale(v) {
    const n = (v.name || "").toLowerCase();
    if (voiceIsFemale(v)) return false;
    return MALE_HINTS.some((h) => new RegExp(`(^|[^a-z])${h}([^a-z]|$)`).test(n));
  }

  /* Prefer a male voice for the language (the agent is masculine), then any voice for the language,
     else null so the browser default is used. Returns {voice, male, exact}. */
  function pickVoice(voices, lang) {
    const norm = (s) => (s || "").replace("_", "-").toLowerCase();
    const want = norm(lang);
    const base = want.split("-")[0];
    const list = (voices || []).filter((v) => v && v.lang);
    const exact = list.filter((v) => norm(v.lang) === want);
    const same = list.filter((v) => norm(v.lang).split("-")[0] === base);
    const maleExact = exact.find(voiceIsMale);
    if (maleExact) return { voice: maleExact, male: true, exact: true };
    const maleSame = same.find(voiceIsMale);
    if (maleSame) return { voice: maleSame, male: true, exact: false };
    const anyExact = exact.find((v) => !voiceIsFemale(v)) || exact[0];
    if (anyExact) return { voice: anyExact, male: false, exact: true };
    const anySame = same.find((v) => !voiceIsFemale(v)) || same[0];
    if (anySame) return { voice: anySame, male: false, exact: false };
    return { voice: null, male: false, exact: false };
  }

  /* An interim recogniser result that is just the agent's own words coming back through the
     microphone is not a caller barge-in. */
  function looksLikeEcho(heard, spoken) {
    const norm = (s) => String(s || "").toLowerCase().replace(/[^\p{L}\p{N}\s]/gu, " ").replace(/\s+/g, " ").trim();
    const h = norm(heard);
    const s = norm(spoken);
    return h.length >= 3 && s.includes(h);
  }

  /* Split a reply into sentence-sized chunks: Chrome stops long utterances after about 15 seconds. */
  function chunkText(text, max = 180) {
    const parts = String(text || "").replace(/\s+/g, " ").trim().split(/(?<=[.!?।])\s+/);
    const out = [];
    let cur = "";
    for (const p of parts) {
      if (!p) continue;
      if ((cur + " " + p).trim().length > max && cur) { out.push(cur); cur = p; } else cur = (cur + " " + p).trim();
    }
    if (cur) out.push(cur);
    return out;
  }

  const CLOSE_TEXT = {
    ENDED: "Call ended.",
    SILENCE: "Call closed because nobody spoke.",
    ESCALATED: "Handed over to a person. The call is closed.",
    ERROR: "The call was closed because of an error.",
  };

  const CLOSE_CODE_TEXT = {
    4401: "The console could not authenticate this call. Reload the page and try again.",
    4404: "That account was not found.",
    4409: "That call is already open somewhere else (another tab or a phone). End it there first, then start again.",
  };

  function timingsText(t) {
    if (!t || typeof t !== "object") return "";
    const bits = Object.entries(t)
      .filter(([, v]) => typeof v === "number" && isFinite(v))
      .map(([k, v]) => `${k.replace(/_ms$/, "").replace(/_/g, " ")} ${Math.round(v)}`);
    return bits.length ? `${bits.join(" · ")} ms` : "";
  }

  /* Turns one server JSON message into UI/audio effects. Pure: ctx = {tts, ttsFallback, resuming}.
     Effects: ready, line{kind,text,dim,interrupted}, speak{role,text}, awaitAudio{text}, chips{...},
     status{value}, system{text,tone}, closed{reason}, audioStart, audioEnd, ttsUnavailable. */
  function planServerMessage(msg, ctx) {
    const fx = [];
    const browserTts = ctx.tts === "browser" || ctx.ttsFallback;
    const say = (role, text, skip) => {
      if (!text || skip) return;
      fx.push(browserTts ? { fx: "speak", role, text } : { fx: "awaitAudio", text });
    };
    switch (msg.type) {
      case "ready":
        fx.push({ fx: "ready", sessionId: msg.session_id, language: msg.language, stt: msg.stt, tts: msg.tts });
        fx.push({ fx: "chips", language: msg.language });
        if (ctx.resuming) {
          fx.push({ fx: "system", text: "Call resumed.", tone: "ok" });
        } else if (msg.greeting) {
          fx.push({ fx: "line", kind: "agent", text: msg.greeting });
          say("agent", msg.greeting);
        }
        fx.push({ fx: "status", value: "listening" });
        break;
      case "transcript":
        if ((msg.speaker || "CUSTOMER").toUpperCase() === "CUSTOMER") fx.push({ fx: "customer", text: msg.text || "" });
        else fx.push({ fx: "line", kind: "agent", text: msg.text || "" });
        break;
      case "filler":
        fx.push({ fx: "line", kind: "agent", text: msg.text || "", dim: true });
        say("filler", msg.text);
        fx.push({ fx: "status", value: "thinking" });
        break;
      case "reply":
        fx.push({ fx: "line", kind: "agent", text: msg.text || "", interrupted: !!msg.interrupted });
        fx.push({ fx: "chips", state: msg.state, agent: msg.agent, language: msg.language,
          timings: msg.timings_ms || null, confirmation: msg.confirmation || null, turnId: msg.turn_id });
        say("agent", msg.text, !!msg.interrupted);
        fx.push({ fx: "status", value: msg.interrupted ? "listening" : "speaking" });
        break;
      case "audio_start": fx.push({ fx: "audioStart", rate: msg.sample_rate || 24000 }); break;
      case "audio_end": fx.push({ fx: "audioEnd" }); break;
      case "warning":
        if (msg.code === "TTS_UNAVAILABLE") fx.push({ fx: "ttsUnavailable" });
        else fx.push({ fx: "system", text: `Warning: ${msg.code || ""} ${msg.message || ""}`.trim(), tone: "warn" });
        break;
      case "silence":
        fx.push({ fx: "line", kind: "agent", text: msg.text || "", silence: true });
        say("silence", msg.text);
        break;
      case "closed":
        fx.push({ fx: "closed", reason: msg.reason || "ENDED" });
        break;
      case "error":
        fx.push({ fx: "system", text: `${msg.code ? msg.code + ": " : ""}${msg.message || "Error"}`, tone: "error" });
        break;
      case "pong": break;
      default: break;
    }
    return fx;
  }

  root.VoiceHarnessLogic = {
    TARGET_RATE, floatToPcm16, pcm16ToFloat, rmsOf, Resampler, Vad, UtteranceGate, recogLang, utteranceLang,
    pickVoice, voiceIsMale, voiceIsFemale, looksLikeEcho, chunkText, planServerMessage, timingsText,
    CLOSE_TEXT, CLOSE_CODE_TEXT,
  };

  if (typeof document === "undefined" || !document.addEventListener) return;
  if (root.__vhNoPanel) return; // the unit-test page loads the logic only

  /* ====================================================================
   * Panel
   * ==================================================================== */

  const L = root.VoiceHarnessLogic;
  const ST = {
    idle: ["Idle", "plain"], connecting: ["Connecting", "warn"], listening: ["Listening", "ok"],
    thinking: ["Thinking", "info"], speaking: ["Speaking", "brand"], ended: ["Ended", "plain"],
  };
  function srCtor() { return root.SpeechRecognition || root.webkitSpeechRecognition || null; }
  const synth = root.speechSynthesis || null;

  function esc(s) {
    return String(s ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }
  function lsGet(k, d) { try { const v = localStorage.getItem(k); return v === null ? d : v; } catch (_) { return d; } }
  function lsSet(k, v) { try { localStorage.setItem(k, v); } catch (_) { /* ignore */ } }

  const vh = {
    ws: null, status: "idle", log: [], interim: "", chips: {}, sessionId: null, accountId: null,
    speechMode: lsGet("unhold.vh.mode", "browser") === "server" ? "server" : "browser",
    bargeIn: lsGet("unhold.vh.barge", "1") !== "0",
    muted: false, userEnded: false, closedByServer: false, resumable: false, resuming: false,
    failed: false, ttsFallback: false, pendingText: "", pendingCustomer: [],
    stt: "browser", tts: "browser", language: "", lastLanguage: "", accountLabel: "",
    pingTimer: null, endTimer: null, sentAt: 0, voiceNote: "", inputNote: "",
    // browser speech
    rec: null, recWanted: false, recQuickEnds: 0, recStartedAt: 0, recErrors: 0,
    tq: [], tSpeaking: false, tGen: 0, tWatch: null, spoken: "",
    // server speech
    mic: null, micCtx: null, micNode: null, micSrc: null, micSilent: null, resampler: null, gate: null,
    play: null, nextTime: 0, sources: [], stream: null, dropAudio: false, oddByte: null,
    interruptSent: false,
  };

  function connected() { return !!vh.ws && vh.ws.readyState === WebSocket.OPEN; }
  function active() { return vh.status !== "idle" && vh.status !== "ended"; }
  function $id(id) { return document.getElementById(id); }

  /* ---------- styles ---------- */
  function injectStyles() {
    if ($id("vh-styles")) return;
    const el = document.createElement("style");
    el.id = "vh-styles";
    el.textContent = `
      .vh [hidden] { display: none !important; }
      .vh { margin-top: 18px; padding-top: 16px; border-top: 1px solid var(--line); }
      .vh-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
      .vh-head h3 { margin: 0 0 2px; font-size: 14px; text-transform: none; letter-spacing: 0; color: var(--ink); }
      .vh-status { font-family: var(--mono, monospace); font-size: 11.5px; font-weight: 600; padding: 4px 10px; border-radius: 999px; border: 1px solid var(--line); background: var(--surface-subtle); color: var(--ink-soft); }
      .vh-status.ok { background: var(--green-soft); color: var(--green); }
      .vh-status.warn { background: var(--amber-soft); color: var(--amber); }
      .vh-status.info, .vh-status.brand { background: var(--brand-soft); color: var(--brand); }
      .vh-status.bad { background: var(--red-soft); color: var(--red); }
      .vh-controls { display: grid; grid-template-columns: minmax(0, 1.4fr) minmax(0, 1fr); gap: 12px; align-items: end; margin: 12px 0 8px; }
      @media (max-width: 760px) { .vh-controls { grid-template-columns: 1fr; } }
      .vh-check { display: flex; align-items: center; gap: 8px; font-size: 12.5px; color: var(--ink-soft); }
      .vh-chips { display: flex; flex-wrap: wrap; gap: 6px; margin: 8px 0; min-height: 22px; }
      .vh-log { height: 260px; overflow: auto; display: flex; flex-direction: column; gap: 6px; padding: 10px; background: var(--surface-subtle); border: 1px solid var(--line); border-radius: 10px; }
      .vh-line { padding: 7px 10px; border-radius: 9px; border: 1px solid var(--line); background: var(--paper); font-size: 13px; line-height: 1.45; white-space: pre-wrap; max-width: 88%; }
      .vh-line .who { display: block; font-family: var(--mono, monospace); font-size: 10.5px; font-weight: 700; letter-spacing: .04em; color: var(--ink-faint); margin-bottom: 2px; }
      .vh-line.customer { align-self: flex-end; background: var(--paper); }
      .vh-line.agent { align-self: flex-start; background: var(--brand-soft); border-color: transparent; }
      .vh-line.dim { opacity: .62; font-style: italic; }
      .vh-line.interim { align-self: flex-end; color: var(--ink-faint); border-style: dashed; background: transparent; }
      .vh-line.system { align-self: center; max-width: 100%; background: transparent; border-style: dashed; color: var(--ink-soft); font-size: 12px; text-align: center; }
      .vh-line.system.warn { color: var(--amber); }
      .vh-line.system.error { color: var(--red); }
      .vh-line.system.ok { color: var(--green); }
      .vh-line .tag { font-size: 10.5px; color: var(--ink-faint); margin-left: 6px; font-style: normal; }
      .vh-type { display: flex; gap: 8px; margin-top: 8px; }
      .vh-type input { flex: 1; padding: 8px 10px; border: 1px solid var(--line-strong); border-radius: var(--radius-sm, 6px); background: var(--paper); color: var(--ink); }
      .vh-note { font-size: 12px; color: var(--ink-faint); margin: 6px 0 0; }
      .vh-note.warn { color: var(--amber); }
    `;
    document.head.appendChild(el);
  }

  /* ---------- rendering ---------- */
  function getForm() { return document.querySelector('form[data-form="adk-agent-chat"]'); }

  function readSelection() {
    const f = getForm();
    const acc = f?.elements?.account_id;
    const lang = f?.elements?.language;
    return {
      accountId: acc?.value || "",
      accountLabel: acc?.selectedOptions?.[0]?.textContent?.trim() || "",
      language: lang?.value || "",
    };
  }

  function mount() {
    const el = $id("vh-root");
    if (!el) return;
    injectStyles();
    if (el.dataset.vhMounted === "1" && el.firstChild) { renderAll(); return; }
    el.dataset.vhMounted = "1";
    const supportsRec = !!srCtor();
    el.innerHTML = `
      <section class="vh" aria-label="Voice call (harness)">
        <div class="vh-head">
          <div>
            <h3>Voice call (harness)</h3>
            <p class="hint" style="margin:0;max-width:78ch">Speak to the inbound agent as the customer picked above. It uses the same account and language as the chat, and every call is logged as a voice session. Use Chrome and allow the microphone, or type below.</p>
          </div>
          <span class="vh-status" id="vh-status" role="status" aria-live="polite">Idle</span>
        </div>
        <div class="vh-controls">
          <div class="field"><label for="vh-mode">Speech mode</label>
            <select id="vh-mode">
              <option value="browser">Browser speech (works now, needs Chrome)</option>
              <option value="server">Server speech (needs the server voice providers)</option>
            </select></div>
          <div class="vh-check"><input type="checkbox" id="vh-barge" /><label for="vh-barge">Allow interrupting the agent</label></div>
        </div>
        <div class="btn-row">
          <button class="btn" type="button" id="vh-start">Start call</button>
          <button class="btn btn-danger" type="button" id="vh-end" disabled>End call</button>
          <button class="btn btn-secondary" type="button" id="vh-mute" disabled>Mute</button>
          <button class="btn btn-secondary" type="button" id="vh-resume" hidden>Resume call</button>
          <span class="muted" id="vh-who" style="font-size:12px"></span>
        </div>
        <p class="vh-note ${supportsRec ? "" : "warn"}" id="vh-support">${supportsRec ? "" : "This browser has no speech recognition (Chrome has it). Browser speech cannot hear you here, but you can still type your side below."}</p>
        <div class="vh-chips" id="vh-chips" aria-label="Call details"></div>
        <div class="vh-log" id="vh-log" role="log" aria-live="polite"></div>
        <div class="vh-type">
          <input id="vh-type" type="text" placeholder="Type instead of speaking, then press Enter" autocomplete="off" aria-label="Type instead of speaking" disabled />
          <button class="btn btn-secondary btn-sm" type="button" id="vh-send" disabled>Send</button>
        </div>
        <p class="vh-note" id="vh-voice-note"></p>
      </section>`;
    renderAll();
  }

  function setStatus(s) { vh.status = s; renderStatus(); renderControls(); }

  function renderStatus() {
    const el = $id("vh-status");
    if (!el) return;
    const [label, tone] = ST[vh.status] || ST.idle;
    el.textContent = label;
    el.className = `vh-status ${tone}`;
  }

  function renderControls() {
    const on = active();
    const live = on && vh.status !== "connecting";
    const set = (id, fn) => { const e = $id(id); if (e) fn(e); };
    set("vh-start", (e) => { e.disabled = on; });
    set("vh-end", (e) => { e.disabled = !on; });
    set("vh-mute", (e) => { e.disabled = !live; e.textContent = vh.muted ? "Unmute" : "Mute"; e.setAttribute("aria-pressed", String(vh.muted)); });
    set("vh-resume", (e) => { e.hidden = !(vh.resumable && !on); });
    set("vh-mode", (e) => { e.value = vh.speechMode; e.disabled = on; });
    set("vh-barge", (e) => { e.checked = vh.bargeIn; });
    set("vh-type", (e) => { e.disabled = !live; });
    set("vh-send", (e) => { e.disabled = !live; });
    set("vh-who", (e) => { e.textContent = vh.accountLabel && on ? `Calling as ${vh.accountLabel}` : ""; });
    set("vh-voice-note", (e) => {
      const warn = active() && vh.inputNote;
      e.textContent = warn || vh.voiceNote || "";
      e.className = `vh-note ${warn ? "warn" : ""}`;
    });
  }

  function chip(text, tone = "plain") { return `<span class="badge ${tone}">${esc(text)}</span>`; }

  function renderChips() {
    const el = $id("vh-chips");
    if (!el) return;
    const c = vh.chips;
    const bits = [];
    if (c.state) bits.push(chip(`state ${c.state}`, c.state === "ESCALATED" ? "bad" : "info"));
    if (c.agent) bits.push(chip(`agent ${c.agent}`));
    if (c.language) bits.push(chip(`language ${typeof languageLabel === "function" ? languageLabel(c.language) : c.language}`));
    if (c.timings) bits.push(chip(c.timings, "plain"));
    if (c.firstSound != null) bits.push(chip(`first sound ${c.firstSound} ms after you finished`, "plain"));
    if (c.confirmation) bits.push(chip(`waiting for your answer: ${c.confirmation.read_back || "a confirmation"}`, "warn"));
    el.innerHTML = bits.join("");
  }

  function lineHtml(l) {
    if (l.kind === "system") return `<div class="vh-line system ${esc(l.tone || "")}">${esc(l.text)}</div>`;
    const who = l.kind === "customer" ? "CUSTOMER" : "AGENT";
    const tags = (l.interrupted ? `<span class="tag">(interrupted)</span>` : "") + (l.silence ? `<span class="tag">(silence prompt)</span>` : "")
      + (l.dim ? `<span class="tag">(filler)</span>` : "");
    return `<div class="vh-line ${l.kind}${l.dim ? " dim" : ""}"><span class="who">${who}</span>${esc(l.text)}${tags}</div>`;
  }

  function renderLog() {
    const el = $id("vh-log");
    if (!el) return;
    const stick = el.scrollHeight - el.scrollTop - el.clientHeight < 40;
    let html = vh.log.map(lineHtml).join("");
    if (vh.interim) html += `<div class="vh-line interim"><span class="who">HEARING</span>${esc(vh.interim)}</div>`;
    if (!html) html = `<div class="muted" style="font-size:12.5px">Press Start call. The agent greets you, then say, for example, "What is my total amount due?" or type it below.</div>`;
    el.innerHTML = html;
    if (stick) el.scrollTop = el.scrollHeight;
  }

  function renderAll() { renderStatus(); renderControls(); renderChips(); renderLog(); }

  function addLine(kind, text, extra = {}) {
    if (!text || !String(text).trim()) return null;
    const l = { kind, text: String(text), ...extra };
    vh.log.push(l);
    renderLog();
    return l;
  }
  function sys(text, tone = "") { addLine("system", text, { tone }); }

  /* ---------- socket ---------- */
  function wsUrl(sel, resume) {
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const actor = (typeof currentActor === "function" && currentActor()) || (root.state && root.state.actor) || lsGet("unhold.actor", "ops.one");
    const q = new URLSearchParams({
      account_id: sel.accountId, actor, stt: vh.stt, tts: vh.tts,
    });
    if (sel.language) q.set("language", sel.language);
    if (resume && vh.sessionId) q.set("session_id", vh.sessionId);
    const sig = root.state && (root.state.actorSignature || root.state.actor_signature);
    if (sig) q.set("sig", sig);
    return `${proto}//${location.host}/api/cms/v1/unhold/voice?${q.toString()}`;
  }

  function send(obj) {
    if (!connected()) return false;
    try { vh.ws.send(JSON.stringify(obj)); return true; } catch (_) { return false; }
  }

  async function startCall(resume = false) {
    if (active()) return;
    const sel = readSelection();
    if (!resume && !sel.accountId) { sys("Pick a customer account in the form above first.", "warn"); return; }
    if (resume) { sel.accountId = vh.accountId || sel.accountId; }
    vh.stt = vh.speechMode === "server" ? "server" : "browser";
    vh.tts = vh.stt;
    vh.accountId = sel.accountId;
    vh.accountLabel = sel.accountLabel || vh.accountLabel;
    vh.language = sel.language;
    vh.userEnded = false; vh.closedByServer = false; vh.failed = false; vh.muted = false;
    vh.resuming = !!resume; vh.resumable = false; vh.inputNote = "";
    vh.pendingText = ""; vh.pendingCustomer = []; vh.interim = ""; vh.sentAt = 0;
    vh.ttsFallback = false; vh.interruptSent = false; vh.dropAudio = false; vh.stream = null;
    if (!resume) { vh.log = []; vh.chips = {}; vh.sessionId = null; vh.lastLanguage = sel.language; }
    renderChips(); renderLog();
    // Inside the click gesture: unlock audio output so the greeting can play.
    try { if (synth) synth.cancel(); } catch (_) { /* ignore */ }
    if (vh.tts === "server") ensurePlayCtx();
    setStatus("connecting");
    sys(resume ? "Reconnecting to the same call..." : `Calling as ${vh.accountLabel || vh.accountId}...`);
    let ws;
    try { ws = new WebSocket(wsUrl(sel, resume)); } catch (err) { failCall(`Could not open the call: ${err.message}`); return; }
    ws.binaryType = "arraybuffer";
    vh.ws = ws;
    ws.onopen = () => {
      clearInterval(vh.pingTimer);
      vh.pingTimer = setInterval(() => send({ type: "ping" }), 15000);
    };
    ws.onmessage = (ev) => onSocketMessage(ev, ws);
    ws.onerror = () => { /* the close handler explains */ };
    ws.onclose = (ev) => onSocketClose(ev, ws);
  }

  function failCall(text) {
    vh.failed = true;
    sys(text, "error");
    teardownAll();
    setStatus("ended");
  }

  function onSocketMessage(ev, ws) {
    if (ws !== vh.ws) return;
    if (typeof ev.data !== "string") { onAudioChunk(ev.data); return; }
    let msg;
    try { msg = JSON.parse(ev.data); } catch (_) { return; }
    const fx = L.planServerMessage(msg, { tts: vh.tts, ttsFallback: vh.ttsFallback, resuming: vh.resuming });
    fx.forEach(applyFx);
    if (msg.type === "ready") vh.resuming = false;
  }

  function applyFx(f) {
    switch (f.fx) {
      case "ready":
        vh.sessionId = f.sessionId || vh.sessionId;
        vh.lastLanguage = f.language || vh.lastLanguage;
        if (f.tts && f.tts !== vh.tts) vh.tts = f.tts;
        if (f.stt && f.stt !== vh.stt) vh.stt = f.stt;
        setStatus("listening");
        startInput();
        break;
      case "chips":
        if (f.language) { vh.chips.language = f.language; vh.lastLanguage = f.language; }
        if (f.state !== undefined) vh.chips.state = f.state;
        if (f.agent !== undefined) vh.chips.agent = f.agent;
        if (f.timings !== undefined) vh.chips.timings = L.timingsText(f.timings);
        if (f.confirmation !== undefined) vh.chips.confirmation = f.confirmation;
        renderChips();
        break;
      case "line": {
        const dim = !!f.dim;
        if (f.kind === "agent" && !dim && !f.silence) vh.pendingCustomer = [];
        addLine(f.kind, f.text, { dim, interrupted: f.interrupted, silence: f.silence });
        break;
      }
      case "customer": {
        const pending = vh.pendingCustomer.shift();
        if (pending) { pending.text = f.text || pending.text; renderLog(); } else addLine("customer", f.text);
        break;
      }
      case "speak":
        speakBrowser(f.text, f.role);
        break;
      case "awaitAudio":
        vh.pendingText = f.text;
        break;
      case "status":
        if (f.value === "listening" && (vh.tSpeaking || vh.tq.length || vh.sources.length || (vh.stream && vh.stream.open))) break;
        if (vh.status !== "ended") setStatus(f.value);
        break;
      case "system": sys(f.text, f.tone); break;
      case "audioStart": onAudioStart(f.rate); break;
      case "audioEnd": onAudioEndMsg(); break;
      case "ttsUnavailable":
        vh.ttsFallback = true;
        sys("The server could not produce audio, so the agent is speaking with this browser's voice.", "warn");
        if (vh.pendingText) { const t = vh.pendingText; vh.pendingText = ""; speakBrowser(t, "agent"); }
        break;
      case "closed": onClosedMsg(f.reason); break;
      default: break;
    }
  }

  function onClosedMsg(reason) {
    vh.closedByServer = true;
    sys(L.CLOSE_TEXT[reason] || `Call closed (${reason}).`, reason === "ERROR" ? "error" : "");
    teardownInput();
    if (vh.pendingText) vh.pendingText = "";
    setStatus("ended");
    clearInterval(vh.pingTimer);
  }

  function onSocketClose(ev, ws) {
    if (ws !== vh.ws) return;
    clearInterval(vh.pingTimer); clearTimeout(vh.endTimer);
    vh.ws = null;
    const code = ev && ev.code;
    if (L.CLOSE_CODE_TEXT[code]) {
      vh.failed = true;
      sys(L.CLOSE_CODE_TEXT[code], "error");
      teardownAll();
      setStatus("ended");
      return;
    }
    if (vh.userEnded || vh.closedByServer) {
      teardownInput();
      if (vh.userEnded && !vh.closedByServer) sys("Call ended.");
      setStatus("ended");
      return;
    }
    // The socket dropped without the server closing the call: offer to resume it.
    teardownAll();
    vh.resumable = !!vh.sessionId;
    sys(vh.sessionId ? "The connection dropped. Resume call reconnects to the same call." : "The connection dropped before the call started. Check that the server is running and try again.", "error");
    setStatus("ended");
  }

  function endCall() {
    if (!active()) return;
    vh.userEnded = true;
    cancelOutput();
    teardownInput();
    if (connected()) {
      send({ type: "end" });
      clearTimeout(vh.endTimer);
      vh.endTimer = setTimeout(() => { try { vh.ws && vh.ws.close(); } catch (_) { /* ignore */ } }, 1500);
    }
    if (vh.status === "connecting") { try { vh.ws && vh.ws.close(); } catch (_) { /* ignore */ } }
    setStatus("ended");
  }

  function teardownAll() {
    teardownInput();
    cancelOutput();
    clearInterval(vh.pingTimer);
    try { vh.ws && vh.ws.close(); } catch (_) { /* ignore */ }
    vh.ws = null;
  }

  /* ---------- sending the caller's words ---------- */
  function sendUtterance(text, confidence) {
    text = (text || "").trim();
    if (!text || !connected()) return;
    const line = addLine("customer", text);
    if (line) vh.pendingCustomer.push(line);
    send({ type: "utterance", text, confidence, language: L.utteranceLang(vh.language || vh.lastLanguage) });
    vh.sentAt = performance.now();
    vh.chips.firstSound = null;
    setStatus("thinking");
  }

  function sendTyped() {
    const inp = $id("vh-type");
    const text = inp ? inp.value.trim() : "";
    if (!text || !connected()) return;
    inp.value = "";
    if (agentSounding()) bargeInNow(true);
    sendUtterance(text, 1.0);
  }

  function noteFirstSound() {
    if (vh.sentAt && vh.chips.firstSound == null) {
      vh.chips.firstSound = Math.round(performance.now() - vh.sentAt);
      renderChips();
    }
  }

  /* ---------- barge-in ---------- */
  function agentSounding() {
    return vh.tSpeaking || vh.tq.length > 0 || vh.sources.length > 0 || !!(vh.stream && vh.stream.open);
  }

  function cancelOutput() {
    vh.tGen++;
    vh.tq = []; vh.tSpeaking = false; clearTimeout(vh.tWatch);
    try { if (synth) synth.cancel(); } catch (_) { /* ignore */ }
    flushPlayback();
  }

  function bargeInNow(force) {
    if (!force && !vh.bargeIn) return;
    if (!agentSounding()) return;
    cancelOutput();
    vh.dropAudio = true;
    if (!vh.interruptSent) { vh.interruptSent = true; send({ type: "interrupt" }); }
    sys("You interrupted the agent.");
    if (active()) setStatus("listening");
    vh.spoken = "";
  }

  /* ---------- browser speech: synthesis ---------- */
  function speakLang() {
    return L.recogLang(vh.lastLanguage || vh.language);
  }

  function speakBrowser(text, role) {
    if (!synth || !root.SpeechSynthesisUtterance) {
      vh.voiceNote = "This browser cannot speak (no speech synthesis). Read the transcript instead.";
      renderControls();
      return;
    }
    if (vh.status === "ended" && vh.userEnded) return;
    vh.interruptSent = false;
    vh.dropAudio = false;
    L.chunkText(text).forEach((c) => vh.tq.push({ text: c, role }));
    vh.spoken = `${vh.spoken} ${text}`.trim().slice(-600);
    pumpSpeech();
  }

  function pumpSpeech() {
    if (vh.tSpeaking || !vh.tq.length) return;
    const item = vh.tq.shift();
    const gen = vh.tGen;
    const lang = speakLang();
    const u = new SpeechSynthesisUtterance(item.text);
    u.lang = lang;
    const pick = L.pickVoice(synth.getVoices(), lang);
    if (pick.voice) u.voice = pick.voice;
    vh.voiceNote = pick.voice
      ? `Voice: ${pick.voice.name} (${pick.voice.lang})${pick.male ? ", male" : ". No male voice for this language in this browser, so a default voice is used."}`
      : "No installed voice for this language; the browser default voice is used.";
    u.rate = 1.0;
    let finished = false;
    const done = () => {
      if (finished || gen !== vh.tGen) return;
      finished = true;
      clearTimeout(vh.tWatch);
      vh.tSpeaking = false;
      if (vh.tq.length) { pumpSpeech(); return; }
      onSpeechFinished();
    };
    u.onstart = () => {
      if (gen !== vh.tGen) return;
      vh.tSpeaking = true;
      noteFirstSound();
      if (active()) setStatus("speaking");
      if (vh.stt === "browser" && !vh.bargeIn) recStop(false);
    };
    u.onend = done;
    u.onerror = done;
    vh.tSpeaking = true;
    clearTimeout(vh.tWatch);
    // Chrome sometimes never fires onend: do not stay "speaking" forever.
    vh.tWatch = setTimeout(done, 4000 + item.text.length * 110);
    renderControls();
    try { synth.speak(u); } catch (_) { done(); }
  }

  function onSpeechFinished() {
    vh.spoken = "";
    if (!active()) return;
    if (vh.status === "speaking") setStatus("listening");
    if (vh.stt === "browser" && !vh.bargeIn && vh.recWanted) setTimeout(() => recStart(), 300);
  }

  /* ---------- browser speech: recognition ---------- */
  function recStart() {
    const SR = srCtor();
    if (!SR) return;
    if (!vh.recWanted || vh.muted || !connected() || vh.rec) return;
    const rec = new SR();
    rec.lang = L.recogLang(vh.language || vh.lastLanguage);
    rec.continuous = true;
    rec.interimResults = true;
    rec.maxAlternatives = 1;
    vh.rec = rec;
    vh.recStartedAt = performance.now();
    rec.onresult = (ev) => onRecResult(ev);
    rec.onerror = (ev) => onRecError(ev);
    rec.onend = () => {
      if (vh.rec !== rec) return;
      vh.rec = null;
      const quick = performance.now() - vh.recStartedAt < 1000;
      vh.recQuickEnds = quick ? vh.recQuickEnds + 1 : 0;
      if (vh.recWanted && !vh.muted && connected() && !(vh.tSpeaking && !vh.bargeIn)) {
        setTimeout(() => recStart(), vh.recQuickEnds > 4 ? 2000 : 250);
      }
    };
    try { rec.start(); } catch (_) { vh.rec = null; }
  }

  function recStop(clearWanted = true) {
    if (clearWanted) vh.recWanted = false;
    const rec = vh.rec;
    vh.rec = null;
    if (rec) {
      rec.onend = null; rec.onresult = null; rec.onerror = null;
      try { rec.abort(); } catch (_) { /* ignore */ }
    }
    if (vh.interim) { vh.interim = ""; renderLog(); }
  }

  function onRecError(ev) {
    const code = ev && ev.error;
    if (code === "not-allowed" || code === "service-not-allowed") {
      vh.recWanted = false;
      vh.inputNote = "The microphone is blocked for this page, so the agent cannot hear you. Allow it in the browser's address bar, then end the call and start a new one, or type below.";
      sys("Microphone permission was denied. You can still type your side below.", "warn");
      renderControls();
    } else if (code === "audio-capture") {
      vh.recWanted = false;
      vh.inputNote = "No microphone was found. Type your side below.";
      sys("No microphone was found. You can still type your side below.", "warn");
      renderControls();
    } else if (code === "network") {
      vh.recErrors++;
      if (vh.recErrors === 3) {
        vh.recWanted = false;
        sys("Chrome's speech recognition could not reach its service (it needs the internet). You can still type below.", "warn");
      }
    }
    // "no-speech" and "aborted" are normal; onend restarts the recogniser.
  }

  function onRecResult(ev) {
    let interim = "";
    const finals = [];
    for (let i = ev.resultIndex; i < ev.results.length; i++) {
      const r = ev.results[i];
      const alt = r[0];
      if (!alt) continue;
      if (r.isFinal) finals.push({ text: (alt.transcript || "").trim(), conf: alt.confidence });
      else interim += alt.transcript;
    }
    const sounding = agentSounding();
    if (interim) {
      if (sounding && L.looksLikeEcho(interim, vh.spoken)) return;
      if (sounding) bargeInNow(false);
      if (!sounding || vh.bargeIn) { vh.interim = interim.trim(); renderLog(); }
    }
    for (const f of finals) {
      if (!f.text) continue;
      if (agentSounding() && L.looksLikeEcho(f.text, vh.spoken)) continue;
      if (agentSounding()) bargeInNow(false);
      vh.interim = "";
      // Chrome reports 0 when it has no score; treat that as a fair 0.8 rather than "certainly wrong".
      const conf = typeof f.conf === "number" && f.conf > 0 ? Math.min(1, f.conf) : 0.8;
      sendUtterance(f.text, conf);
    }
  }

  /* ---------- server speech: microphone, resampler, VAD ---------- */
  const WORKLET_SRC = `
    class VhCapture extends AudioWorkletProcessor {
      constructor() { super(); this.buf = new Float32Array(1024); this.n = 0; }
      process(inputs) {
        const ch = inputs[0] && inputs[0][0];
        if (!ch) return true;
        for (let i = 0; i < ch.length; i++) {
          this.buf[this.n++] = ch[i];
          if (this.n === this.buf.length) { this.port.postMessage(this.buf.slice(0)); this.n = 0; }
        }
        return true;
      }
    }
    registerProcessor("vh-capture", VhCapture);`;

  function startInput() {
    vh.inputNote = "";
    if (vh.stt === "browser") {
      if (!srCtor()) {
        vh.inputNote = "This browser has no speech recognition (use Chrome). Type your side below.";
        sys("This browser cannot recognise speech, so type your side below. The agent's replies are still spoken.", "warn");
        renderControls();
        return;
      }
      vh.recWanted = true; vh.recQuickEnds = 0; vh.recErrors = 0;
      recStart();
    } else {
      startServerMic();
    }
    renderControls();
  }

  async function startServerMic() {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      vh.inputNote = "The microphone needs a secure page (https or localhost). Type your side below.";
      sys("The microphone is not available on this page. You can still type your side below.", "warn");
      renderControls();
      return;
    }
    let stream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({
        audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
      });
    } catch (err) {
      vh.inputNote = "The microphone is blocked or missing, so the agent cannot hear you. Allow it in the address bar, then end the call and start a new one, or type below.";
      sys(`Microphone not available (${err && err.name ? err.name : "error"}). You can still type your side below.`, "warn");
      renderControls();
      return;
    }
    if (!active() || vh.stt !== "server") { stream.getTracks().forEach((t) => t.stop()); return; }
    try {
      const AC = root.AudioContext || root.webkitAudioContext;
      const ctx = new AC();
      if (ctx.state === "suspended") await ctx.resume().catch(() => {});
      vh.mic = stream; vh.micCtx = ctx;
      vh.micSrc = ctx.createMediaStreamSource(stream);
      vh.resampler = new L.Resampler(ctx.sampleRate);
      vh.gate = new L.UtteranceGate();
      vh.micSilent = ctx.createGain();
      vh.micSilent.gain.value = 0;
      vh.micSilent.connect(ctx.destination);
      let node = null;
      if (ctx.audioWorklet && root.AudioWorkletNode) {
        try {
          const url = URL.createObjectURL(new Blob([WORKLET_SRC], { type: "application/javascript" }));
          await ctx.audioWorklet.addModule(url);
          URL.revokeObjectURL(url);
          node = new AudioWorkletNode(ctx, "vh-capture");
          node.port.onmessage = (e) => onMicChunk(e.data);
        } catch (_) { node = null; }
      }
      if (!node) {
        node = ctx.createScriptProcessor(2048, 1, 1);
        node.onaudioprocess = (e) => onMicChunk(new Float32Array(e.inputBuffer.getChannelData(0)));
      }
      vh.micNode = node;
      vh.micSrc.connect(node);
      node.connect(vh.micSilent);
    } catch (err) {
      vh.inputNote = "Could not start the microphone. Type your side below.";
      sys(`Could not start audio capture (${err.message}).`, "warn");
      stopMic();
    }
    renderControls();
  }

  function onMicChunk(f32) {
    if (vh.muted || !connected() || !vh.resampler || !vh.gate) return;
    const pcmF = vh.resampler.push(f32);
    if (!pcmF.length) return;
    const ms = (pcmF.length / L.TARGET_RATE) * 1000;
    const sounding = agentSounding();
    if (sounding && !vh.bargeIn) { vh.gate.reset(); return; }
    const actions = vh.gate.push(L.floatToPcm16(pcmF), L.rmsOf(pcmF), ms);
    for (const a of actions) {
      if (a.type === "start") {
        if (sounding) bargeInNow(false);
        vh.interim = "(hearing you...)"; renderLog();
        if (vh.status !== "thinking") setStatus("listening");
      } else if (a.type === "audio") {
        try { vh.ws.send(a.pcm.buffer); } catch (_) { /* socket closing */ }
      } else if (a.type === "end") {
        send({ type: "audio_end" });
        vh.interim = ""; renderLog();
        vh.sentAt = performance.now(); vh.chips.firstSound = null;
        setStatus("thinking");
      }
    }
  }

  function stopMic() {
    try { vh.micNode && vh.micNode.disconnect(); } catch (_) { /* ignore */ }
    try { vh.micSrc && vh.micSrc.disconnect(); } catch (_) { /* ignore */ }
    try { vh.micSilent && vh.micSilent.disconnect(); } catch (_) { /* ignore */ }
    if (vh.micNode && vh.micNode.port) vh.micNode.port.onmessage = null;
    if (vh.micCtx) { try { vh.micCtx.close(); } catch (_) { /* ignore */ } }
    if (vh.mic) vh.mic.getTracks().forEach((t) => { try { t.stop(); } catch (_) { /* ignore */ } });
    vh.mic = vh.micCtx = vh.micNode = vh.micSrc = vh.micSilent = vh.resampler = vh.gate = null;
  }

  function teardownInput() {
    recStop(true);
    stopMic();
    if (vh.interim) { vh.interim = ""; renderLog(); }
  }

  /* ---------- server speech: playback ---------- */
  function ensurePlayCtx() {
    if (!vh.play) {
      const AC = root.AudioContext || root.webkitAudioContext;
      if (!AC) return null;
      vh.play = new AC();
      vh.nextTime = vh.play.currentTime;
    }
    if (vh.play.state === "suspended") vh.play.resume().catch(() => {});
    return vh.play;
  }

  function onAudioStart(rate) {
    // Server audio is flowing after all (the fallback guess was wrong): stop the browser voice so they do not overlap.
    if (vh.tSpeaking || vh.tq.length) {
      vh.tGen++; vh.tq = []; vh.tSpeaking = false; clearTimeout(vh.tWatch);
      try { if (synth) synth.cancel(); } catch (_) { /* ignore */ }
    }
    vh.stream = { rate, open: true };
    vh.dropAudio = false; vh.oddByte = null; vh.interruptSent = false;
    vh.ttsFallback = false; vh.pendingText = "";
    if (active()) setStatus("speaking");
  }

  function onAudioChunk(buf) {
    if (vh.dropAudio || !vh.stream || !(buf && buf.byteLength)) return;
    const ctx = ensurePlayCtx();
    if (!ctx) return;
    let bytes = new Uint8Array(buf);
    if (vh.oddByte !== null) {
      const merged = new Uint8Array(bytes.length + 1);
      merged[0] = vh.oddByte; merged.set(bytes, 1);
      bytes = merged; vh.oddByte = null;
    }
    if (bytes.length % 2) { vh.oddByte = bytes[bytes.length - 1]; bytes = bytes.subarray(0, bytes.length - 1); }
    const n = bytes.length / 2;
    if (!n) return;
    const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    const ab = ctx.createBuffer(1, n, vh.stream.rate);
    const ch = ab.getChannelData(0);
    for (let i = 0; i < n; i++) ch[i] = view.getInt16(i * 2, true) / 32768;
    const src = ctx.createBufferSource();
    src.buffer = ab;
    src.connect(ctx.destination);
    const now = ctx.currentTime;
    if (vh.nextTime < now) vh.nextTime = now + 0.03;
    src.start(vh.nextTime);
    vh.nextTime += ab.duration;
    vh.sources.push(src);
    noteFirstSound();
    src.onended = () => {
      vh.sources = vh.sources.filter((s) => s !== src);
      maybePlaybackDone();
    };
  }

  function onAudioEndMsg() {
    if (vh.stream) vh.stream.open = false;
    maybePlaybackDone();
  }

  function maybePlaybackDone() {
    if (vh.sources.length || (vh.stream && vh.stream.open)) return;
    vh.stream = null;
    if (active() && vh.status === "speaking") setStatus("listening");
  }

  function flushPlayback() {
    vh.sources.forEach((s) => { s.onended = null; try { s.stop(); } catch (_) { /* ignore */ } });
    vh.sources = [];
    if (vh.stream) vh.stream.open = false;
    vh.stream = null;
    if (vh.play) vh.nextTime = vh.play.currentTime;
  }

  /* ---------- events ---------- */
  document.addEventListener("click", (e) => {
    const t = e.target.closest && e.target.closest("button");
    if (!t || !t.id || t.id.indexOf("vh-") !== 0) return;
    if (t.id === "vh-start") { startCall(false); return; }
    if (t.id === "vh-resume") { startCall(true); return; }
    if (t.id === "vh-end") { endCall(); return; }
    if (t.id === "vh-send") { sendTyped(); return; }
    if (t.id === "vh-mute") {
      vh.muted = !vh.muted;
      if (vh.stt === "browser") { if (vh.muted) recStop(false); else { vh.recWanted = true; recStart(); } }
      else if (vh.mic) vh.mic.getAudioTracks().forEach((tr) => { tr.enabled = !vh.muted; });
      if (vh.muted) { vh.interim = ""; renderLog(); vh.gate && vh.gate.reset(); }
      renderControls();
    }
  });

  document.addEventListener("change", (e) => {
    if (e.target.id === "vh-mode") { vh.speechMode = e.target.value === "server" ? "server" : "browser"; lsSet("unhold.vh.mode", vh.speechMode); }
    if (e.target.id === "vh-barge") { vh.bargeIn = !!e.target.checked; lsSet("unhold.vh.barge", vh.bargeIn ? "1" : "0"); }
  });

  document.addEventListener("keydown", (e) => {
    if (e.target && e.target.id === "vh-type" && e.key === "Enter") { e.preventDefault(); sendTyped(); }
  });

  if (synth && synth.addEventListener) synth.addEventListener("voiceschanged", () => { /* picked at speak time */ });
  window.addEventListener("beforeunload", () => { if (active()) { try { send({ type: "end" }); } catch (_) { /* ignore */ } } });

  /* Re-mount whenever the Voice Agents page redraws (it rebuilds the card; the call state lives here). */
  const prevRender = root.renderAgents;
  if (typeof prevRender === "function") {
    root.renderAgents = async function renderAgentsVH() {
      const out = await prevRender.apply(this, arguments);
      mount();
      return out;
    };
  }
  document.addEventListener("DOMContentLoaded", mount);
  mount();

  root.VoiceHarness = { mount, state: vh, startCall, endCall };
})(typeof window !== "undefined" ? window : globalThis);
