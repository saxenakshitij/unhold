/* Shared test cases for the pure logic in ../voice_harness.js.
   Browser: open voice_harness_test.html. Node: node --test crm/web/tests/voice_harness.test.mjs */
(function (root) {
  "use strict";

  function sine(n, rate, hz, amp, start = 0) {
    const a = new Float32Array(n);
    for (let i = 0; i < n; i++) a[i] = amp * Math.sin((2 * Math.PI * hz * (i + start)) / rate);
    return a;
  }

  function tests(L, assert) {
    const T = [];
    const t = (name, fn) => T.push([name, fn]);
    const near = (a, b, eps, msg) => assert(Math.abs(a - b) <= eps, `${msg || ""} expected ${b}, got ${a}`);

    t("floatToPcm16 clamps and scales", () => {
      const p = L.floatToPcm16(Float32Array.from([0, 1, -1, 0.5, 2, -2]));
      assert(p[0] === 0 && p[1] === 32767 && p[2] === -32768, "extremes");
      assert(p[3] === 16384, "half scale");
      assert(p[4] === 32767 && p[5] === -32768, "clamped");
      const back = L.pcm16ToFloat(p);
      near(back[3], 0.5, 0.001, "round trip");
    });

    t("rmsOf of a sine is amp/sqrt2", () => {
      near(L.rmsOf(sine(4800, 48000, 440, 0.5)), 0.5 / Math.SQRT2, 0.01);
      assert(L.rmsOf(new Float32Array(0)) === 0, "empty");
    });

    t("Resampler 48k -> 16k gives a third of the samples, streaming-safe", () => {
      const whole = sine(4800, 48000, 440, 0.5);
      const a = new L.Resampler(48000).push(whole);
      assert(a.length === 1600, `length ${a.length}`);
      near(L.rmsOf(a), 0.5 / Math.SQRT2, 0.02, "level kept");
      const r2 = new L.Resampler(48000);
      const parts = [];
      for (let i = 0; i < whole.length; i += 1000) parts.push(...r2.push(whole.subarray(i, i + 1000)));
      assert(Math.abs(parts.length - 1600) <= 1, `chunked length ${parts.length}`);
      for (let i = 0; i < 1590; i++) assert(Math.abs(parts[i] - a[i]) < 1e-4, `chunk mismatch at ${i}`);
    });

    t("Resampler 44.1k -> 16k keeps the duration", () => {
      const r = new L.Resampler(44100);
      let n = 0;
      for (let i = 0; i < 100; i++) n += r.push(sine(441, 44100, 300, 0.4, i * 441)).length;
      near(n, 16000, 2, "1 second of audio");
    });

    t("Resampler 16k passes through", () => {
      const x = sine(320, 16000, 200, 0.3);
      const y = new L.Resampler(16000).push(x);
      assert(y.length === 320 && y[10] === x[10], "identical");
    });

    t("Resampler attenuates content above the new Nyquist (anti-alias)", () => {
      const out = new L.Resampler(48000).push(sine(4800, 48000, 12000, 0.5));
      assert(L.rmsOf(out) < 0.4 * (0.5 / Math.SQRT2), `12 kHz tone leaked: ${L.rmsOf(out)}`);
    });

    // spec: [[rms, ms, count], ...]; returns [event, time] pairs
    const run = (vad, spec) => {
      const ev = [];
      let clock = 0;
      for (const [rms, ms, n] of spec) {
        for (let i = 0; i < n; i++) { const e = vad.process(rms, ms); clock += ms; if (e) ev.push([e, clock]); }
      }
      return ev;
    };

    t("Vad: silence then speech starts after ~300 ms and ends after ~800 ms", () => {
      const ev = run(new L.Vad(), [[0.003, 20, 50], [0.1, 20, 40], [0.003, 20, 60]]);
      assert(ev.length === 2 && ev[0][0] === "start" && ev[1][0] === "end", JSON.stringify(ev));
      near(ev[0][1], 1000 + 300, 20, "start time");
      near(ev[1][1], 1000 + 800 + 800, 20, "end time");
    });

    t("Vad: a short click does not start an utterance", () => {
      const ev = run(new L.Vad(), [[0.003, 20, 20], [0.2, 20, 5], [0.003, 20, 40]]);
      assert(ev.length === 0, JSON.stringify(ev));
    });

    t("Vad: a pause shorter than 800 ms does not end the utterance", () => {
      const ev = run(new L.Vad(), [[0.1, 20, 30], [0.003, 20, 30], [0.1, 20, 30], [0.003, 20, 60]]);
      assert(ev.map((e) => e[0]).join() === "start,end", JSON.stringify(ev));
    });

    t("Vad: the noise floor adapts and never drops below the minimum threshold", () => {
      const quiet = new L.Vad();
      let started = false;
      for (let i = 0; i < 400; i++) if (quiet.process(0.01, 20) === "start") started = true;
      assert(!started, "0.01 hum is under the minimum threshold");
      const hum = new L.Vad({ noiseInit: 0.004 });
      for (let i = 0; i < 400; i++) hum.process(0.008, 20);
      assert(hum.noise > 0.006, `noise floor rose to ${hum.noise}`);
      assert(hum.threshold >= 0.012, "never below the minimum");
    });

    t("Vad: a very long utterance is cut at the maximum", () => {
      const ev = run(new L.Vad({ maxUtteranceMs: 2000 }), [[0.2, 20, 105]]);
      assert(ev.map((e) => e[0]).join() === "start,end", JSON.stringify(ev));
    });

    t("UtteranceGate: pre-roll goes out with the start, silence sends nothing, audio_end closes", () => {
      const g = new L.UtteranceGate();
      const out = [];
      let id = 0;
      const feed = (rms, n) => { for (let i = 0; i < n; i++) out.push(...g.push(Int16Array.of(++id), rms, 20)); };
      feed(0.003, 50);
      assert(out.length === 0, "silence sends nothing");
      feed(0.1, 30);
      assert(out[0].type === "start", "start first");
      const audio = out.filter((a) => a.type === "audio");
      // speech began at frame 51; ~200 ms (10 frames) of pre-roll precedes it
      assert(audio[0].pcm[0] >= 51 - 12 && audio[0].pcm[0] <= 51 - 8, `pre-roll begins at frame ${audio[0].pcm[0]}`);
      feed(0.003, 50);
      assert(out[out.length - 1].type === "end", "ends with end");
      assert(out.filter((a) => a.type === "start").length === 1, "one start");
      const ids = out.filter((a) => a.type === "audio").map((a) => a.pcm[0]);
      assert(ids[ids.length - 1] > 80, "includes the trailing silence");
      assert(ids.every((v, i, a) => i === 0 || v === a[i - 1] + 1), "contiguous frames, no gaps or duplicates");
    });

    t("recogLang / utteranceLang mapping", () => {
      assert(L.recogLang("") === "en-IN" && L.recogLang("en") === "en-IN", "english");
      assert(L.recogLang("hi") === "hi-IN", "hindi");
      assert(L.recogLang("hinglish") === "en-IN", "hinglish recognised as en-IN");
      assert(L.utteranceLang("hinglish") === "hinglish" && L.utteranceLang("hi") === "hi-IN" && L.utteranceLang("") === "en-IN", "utterance language");
      assert(L.recogLang("zz") === "en-IN", "unknown falls back");
    });

    t("pickVoice prefers a male voice for the language", () => {
      const v = [
        { name: "Google हिन्दी", lang: "hi-IN" },
        { name: "Google UK English Male", lang: "en-GB" },
        { name: "Samantha", lang: "en-US" },
        { name: "Rishi", lang: "en-IN" },
        { name: "Lekha", lang: "hi-IN" },
        { name: "Hemant", lang: "hi-IN" },
      ];
      assert(L.pickVoice(v, "en-IN").voice.name === "Rishi", "en-IN male");
      assert(L.pickVoice(v, "hi-IN").voice.name === "Hemant", "hi-IN male");
      const noMale = L.pickVoice([{ name: "Google हिन्दी", lang: "hi-IN" }], "hi-IN");
      assert(noMale.voice && !noMale.male, "falls back to the only voice there is");
      const base = L.pickVoice([{ name: "Google UK English Male", lang: "en-GB" }, { name: "Zira", lang: "en-IN" }], "en-IN");
      assert(base.voice.name === "Google UK English Male" && base.male, "a male voice of the same language beats a female exact match");
      assert(L.pickVoice([], "en-IN").voice === null, "no voices: browser default");
      assert(L.pickVoice([{ name: "Tamil", lang: "ta-IN" }], "en-IN").voice === null, "other language: default");
      assert(L.voiceIsMale({ name: "Microsoft Ravi - English (India)" }) && !L.voiceIsMale({ name: "Google US English Female" }), "male detection");
    });

    t("looksLikeEcho recognises the agent's own words", () => {
      assert(L.looksLikeEcho("your balance is", "Hello, your balance is 4,000 rupees."), "echo");
      assert(!L.looksLikeEcho("stop wait", "Hello, your balance is 4,000 rupees."), "real speech");
      assert(!L.looksLikeEcho("a", "a b c"), "too short to judge");
    });

    t("chunkText splits long replies at sentence ends", () => {
      const text = "One sentence here. Another sentence follows! And a third one? " + "word word word. ".repeat(20);
      const c = L.chunkText(text, 60);
      assert(c.length >= 4 && c.every((x) => x.length > 0), JSON.stringify(c.map((x) => x.length)));
      assert(L.chunkText("Short.").join("") === "Short.", "short stays whole");
      assert(L.chunkText("").length === 0, "empty");
    });

    t("timingsText", () => {
      const s = L.timingsText({ stt_ms: 120.4, llm_ms: 900, total_ms: 1320 });
      assert(s === "stt 120 · llm 900 · total 1320 ms", s);
      assert(L.timingsText(null) === "" && L.timingsText({}) === "", "empty");
    });

    const kinds = (fx) => fx.map((f) => f.fx).join(",");

    t("planServerMessage: ready speaks the greeting in browser mode", () => {
      const fx = L.planServerMessage({ type: "ready", session_id: "s1", language: "en", stt: "browser", tts: "browser", greeting: "Hello" }, { tts: "browser" });
      assert(kinds(fx) === "ready,chips,line,speak,status", kinds(fx));
      assert(fx.find((f) => f.fx === "speak").text === "Hello" && fx[0].sessionId === "s1", "content");
    });

    t("planServerMessage: server tts awaits audio instead of speaking", () => {
      const fx = L.planServerMessage({ type: "reply", turn_id: 1, text: "Your due is 500", state: "ACTIVE", agent: "billing", language: "en", confirmation: null, interrupted: false, timings_ms: { total_ms: 900 } }, { tts: "server" });
      assert(kinds(fx) === "line,chips,awaitAudio,status", kinds(fx));
      const chips = fx.find((f) => f.fx === "chips");
      assert(chips.state === "ACTIVE" && chips.agent === "billing" && chips.timings.total_ms === 900, "chips");
    });

    t("planServerMessage: TTS fallback speaks with the browser", () => {
      const fx = L.planServerMessage({ type: "reply", text: "Hi", interrupted: false }, { tts: "server", ttsFallback: true });
      assert(fx.some((f) => f.fx === "speak"), kinds(fx));
      const w = L.planServerMessage({ type: "warning", code: "TTS_UNAVAILABLE" }, { tts: "server" });
      assert(kinds(w) === "ttsUnavailable", kinds(w));
    });

    t("planServerMessage: an interrupted reply is shown but not spoken", () => {
      const fx = L.planServerMessage({ type: "reply", text: "Your bal", interrupted: true }, { tts: "browser" });
      assert(!fx.some((f) => f.fx === "speak") && fx.find((f) => f.fx === "line").interrupted === true, kinds(fx));
    });

    t("planServerMessage: filler dimmed, silence spoken, closed and errors surfaced", () => {
      const f = L.planServerMessage({ type: "filler", text: "One moment please." }, { tts: "browser" });
      assert(f[0].dim === true && f.some((x) => x.fx === "speak" && x.role === "filler"), kinds(f));
      const s = L.planServerMessage({ type: "silence", text: "Are you still there?" }, { tts: "browser" });
      assert(s.some((x) => x.fx === "speak" && x.role === "silence"), kinds(s));
      const c = L.planServerMessage({ type: "closed", reason: "SILENCE" }, { tts: "browser" });
      assert(c[0].fx === "closed" && c[0].reason === "SILENCE", kinds(c));
      const e = L.planServerMessage({ type: "error", code: "X", message: "bad" }, { tts: "browser" });
      assert(e[0].fx === "system" && e[0].tone === "error" && /X: bad/.test(e[0].text), kinds(e));
      const tr = L.planServerMessage({ type: "transcript", speaker: "CUSTOMER", text: "hello" }, { tts: "browser" });
      assert(tr[0].fx === "customer" && tr[0].text === "hello", kinds(tr));
      assert(L.planServerMessage({ type: "pong" }, { tts: "browser" }).length === 0, "pong ignored");
    });

    t("planServerMessage: a resumed call does not repeat the greeting", () => {
      const fx = L.planServerMessage({ type: "ready", session_id: "s1", greeting: "Hello again" }, { tts: "browser", resuming: true });
      assert(!fx.some((f) => f.fx === "speak" || f.fx === "line") && fx.some((f) => f.fx === "system"), kinds(fx));
    });

    return T;
  }

  root.VoiceHarnessTests = tests;
})(typeof window !== "undefined" ? window : globalThis);
