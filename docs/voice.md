# The voice layer (W7)

There are two ways to speak to the inbound agent, and both run on the harness:

1. **Turn by turn** (this layer's `/unhold/voice` socket, described below): speech-to-text in,
   one harness turn, text-to-speech out. The fallback, and the one with server STT and TTS.
2. **Gemini Live relay** (next section): a Gemini Live agent (native audio) does the talking and
   listening, and the specialist agents answer behind it.

Inbound calls run on the turn-based **voice harness**
(`agents.harness.orchestrator.run_turn`). The voice layer wraps it: speech-to-text in, one
harness turn, text-to-speech out. The harness is never bypassed: it owns verification, read-backs
and "yes before a write"; voice only changes how the words travel.

```
browser mic ──(text, or PCM16 16 kHz)──> WebSocket ──> [STT] ──> run_turn ──> reply text
browser speaker <──(text, or PCM16 24 kHz)── WebSocket <── [TTS] <───────────────┘
```

Code: `agents/voice/` (`provider.py` interfaces and provider choice, `gemini_stt.py`,
`google_cloud.py`, `session.py` the per-call state machine), `cms/api/r_voice.py` the route,
tests in `cms/tests/test_voice_ws.py`.

## Inbound on Gemini Live: the relay

`agents/voice/live_relay.py`, served by `run_live_voice_session` (`agents/runtime.py`) for mode
`INBOUND` (alias `HARNESS_LIVE`) on the two live sockets `/api/cms/v1/unhold/live/{account_id}` and
`/api/cms/v1/unhold/live?caller_phone=...` (the browser client is Voice Studio, "Inbound Support (Gemini
Live voice + specialist agents)"). The consumer app's call support uses it too.

```
caller audio -> Gemini Live agent (ADK Runner.run_live, ADK_LIVE_MODEL, native audio, barge-in)
                    | one tool:  harness_turn(message)      "exactly what the caller just said"
                    v
               run_turn(account, message, session_id=<the call's voice session>)   [the harness]
                    | coordinator -> specialist -> checked tools, verification, read-back, yes
                    v
               {"reply", "state", "language", "confirmation_pending"}  -> the Live agent says the reply
```

* The Live agent's only job is conversation audio. Its instruction (English text, multilingual
  behaviour) says: greet briefly, relay every request, question or answer (including yes or no to a
  read-back) with the caller's own words in their own language and script, say the returned reply in
  the caller's language keeping every number, amount, date, name and request number exactly, never
  answer a banking question or say a request is done unless the reply says so, at most one short
  filler while the tool runs, close politely on silence or goodbye, never mention the tool. The reply
  may be `en-IN`, `hi-IN` or `hinglish` (the harness's own language modes); for another language
  the agent says the same content in that language.
* The harness stays the authority for everything: verification (see below), the read-back and the
  caller's yes before every change, exactly-once writes, care and out-of-scope guardrails, and the
  one account the call is bound to. The tool takes the caller's words and nothing else: the model
  cannot choose the account or the session. `caller_verified` on the socket is not read for an
  inbound call.
* One turn at a time per call (the harness's turn lease). A `harness_turn` that finds the lease taken
  returns "One moment please, I'm still working on your last request." (`busy: true`) and starts no
  turn. The tool never raises: a harness failure is a short polite apology the agent speaks
  (`error` is set). A turn that has begun a write is shielded from cancellation (a barge-in).
* The call's voice session is the harness's own (`agent` `coordinator`, direction `INBOUND`, channel
  `VOICE`), so the dashboards credit the coordinator and its specialists. `run_turn(session_id=...)`
  accepts the row `_ensure_voice_session` opens (it is made by the harness's own `_ensure_session`).
* **The record of the call is the harness's turns**: CUSTOMER is the words the Live agent relayed,
  AGENT is the reply it was asked to say, masked at rest and attributed to the agent that answered.
  The Live transcription (input and output) is streamed to the console but **not stored again as
  turns** (that would put every exchange in the record twice); what was actually spoken is in the
  call audio recording (`var/recordings`). The greeting, a filler, a goodbye spoken without a
  harness turn, and any deviation of the voice from the reply are therefore only in the audio.
* When a harness turn ends the call (`COMPLETED`, `ESCALATED`, `FAILED`) the runtime sends
  `agent_hangup` once the reply has been spoken. Without `GEMINI_API_KEY` the socket falls back to
  typed text: `{"type":"text"}` runs the same harness turn and the reply comes back as text.
* Events to the console: the usual `session` (now with `mode` and `verification_required`), `audio`,
  `input_transcript`, `output_transcript`, `interrupted`, `turn_complete`, and `tool` with
  `name: "harness_turn"` and the tool result.

Tests: `cms/tests/test_live_relay.py` (the tool, the agent, the runtime with a fake `run_live`),
no network. By hand, `scripts/relay_text_check.py` runs the relay agent through the ADK Runner in
**text mode** (`ADK_TEXT_MODEL`; the Live model cannot be driven by text) over the real harness and
the real Gemini engine. Seen (verification off): in English, Hindi, Hinglish, Tamil and Marathi the
model called `harness_turn` with the caller's words verbatim (every call), said the harness's reply
faithfully (same facts, request numbers digit for digit once the instruction said so), translated it
into Tamil and Marathi when the harness answered in English or Hindi, and the change needed the
read-back and a second relay call with the yes. Weak spots seen: a text model joined a request
number's digits into one numeral until the instruction forbade it; Hinglish callers are greeted in
English; the harness answers a Tamil or Marathi caller in Hindi or English (it has three language
modes), so those callers depend on the model translating. **Not tested in CI: real audio, the real Live model's tool calling and faithfulness,
barge-in during a tool call, and the latency of a spoken round trip.**

## Caller verification is a setting

`CMS_REQUIRE_CALLER_VERIFICATION` (`cms/core/config.py`; `.env.example`). **Default true** in
code: the secure default, the caller identifies with any one of date of birth, father's name or card
last four (PD-02). **`CMS_REQUIRE_CALLER_VERIFICATION=0`** (set in the owner's local `.env`; `0`,
`false`, `no`, `off`) means no authentication anywhere for now:

* the harness never asks: at the start of every turn `_snapshot` marks an unverified call verified
  for the call's own account (`verified_at`, `verified_account_id`, `verification_method =
  NOT_REQUIRED`), so the checkpoint's verification gate passes by the same mechanism a passed check
  uses; a call that lapses after a long silence is marked again, never asked. The fixed phrases
  `ASK_VERIFY` and `VERIFY_RETRY` are then never used;
* the coordinator prompt does not tell the model to collect verification: lines marked `[[VERIFY]]`
  in `agents/prompts/coordinator/*.md` are rendered only when it is required, lines marked
  `[[NO_VERIFY]]` only when it is not (`prompt_manager.render_verification`); a prompt published
  before the setting existed (no marked lines) gets an explicit "never ask" section instead. The
  prompt hash changes with the setting (the manifest records `caller_verification`). Prompts are
  seeded from the files once: run `make reset` to publish the marked text to an existing database;
* the outbound live agents' security questions (KBA: `CURRENT_LIVE_KBA_REQUIRED`,
  `get_caller_security_question`, `verify_caller_security_answer`, `_require_kba_verified`,
  `init_kba_session`) are skipped: the caller counts as verified.

What does **not** change: the call is bound to the ONE account chosen for it (the harness and the
checkpoint scope every tool to that account; an utterance naming another customer's account does not
change it, and a session of one account is never adopted for another); the read-back and the yes
before every change; care signals and guardrails; exactly-once writes. The one-time code for an
e-mail change is not identification and stays. The tests set the variable to `1` in
`cms/tests/conftest.py`, and `scripts/run_evals.py` forces it to `1`, so the verified path stays
covered; the off mode has its own tests (`cms/tests/test_no_verification.py`).

## The WebSocket

`GET /api/cms/v1/unhold/voice` (WebSocket). Query parameters:

| parameter | meaning |
|---|---|
| `account_id` | required |
| `actor`, `sig` | the same auth as `/unhold/live/{account_id}`: `sig` = HMAC-SHA256(`CMS_ACTOR_SECRET`, `actor`), or the `X-Actor` / `X-Actor-Signature` headers. No secret configured: open. |
| `language` | optional `en-IN` \| `hi-IN` \| `hinglish` (the call's starting language; the caller's own words still win) |
| `session_id` | optional: resume an existing call |
| `stt` | `browser` (default) or `server` |
| `tts` | `browser` (default) or `server` |

The socket is accepted first and closed with a code afterwards, so a browser can read the code.
Before closing, an `{"type":"error","code":...}` frame says why.

| close code | meaning |
|---|---|
| 4401 | not authenticated |
| 4404 | unknown account, unknown `session_id`, or a session of another account |
| 4409 | the call's harness turn lease is held (another turn is running) |
| 1000 | normal end (after a `closed` frame) |

### Client to server

| frame | meaning |
|---|---|
| `{"type":"utterance","text","confidence","language"}` | a final transcript the browser produced (`stt=browser`) |
| binary | PCM16 little-endian mono 16 kHz caller audio (`stt=server`), at most 30 s per utterance |
| `{"type":"audio_end"}` | the client's voice-activity detection heard the end of the utterance; the server transcribes what it collected (under 0.2 s is ignored as a click) |
| `{"type":"interrupt"}` | the caller started speaking over the agent (see Barge-in) |
| `{"type":"ping"}` | answered with `{"type":"pong"}` |
| `{"type":"end"}` | hang up |

### Server to client

| frame | meaning |
|---|---|
| `{"type":"ready","session_id","language","stt","tts","greeting"}` | first frame. `greeting` is a fixed phrase from the locale pack (`GREETING`; `HOW_CAN_I_HELP` on a resumed call), spoken like a reply, stored as an agent turn, no model call. `stt` is the *effective* mode (see below) |
| `{"type":"transcript","speaker":"CUSTOMER","text"}` | what was heard (echoed for `stt=browser`) |
| `{"type":"filler","text"}` | the turn is slower than `VOICE_TURN_FILLER_S` (1.5 s): `FILLER` phrase, at most once per turn, spoken too with `tts=server` |
| `{"type":"reply","turn_id","text","state","agent","language","confirmation","interrupted","timings_ms":{"stt","harness","tts"}}` | the harness's reply. `turn_id` is the stored agent turn. `timings_ms.tts` is the time to the first audio chunk |
| `{"type":"audio_start","sample_rate":24000,"encoding":"pcm16"}`, binary chunks (at most 8 KB, even length), `{"type":"audio_end"}` | `tts=server`: the reply frame goes out when the first chunk is ready, then the audio |
| `{"type":"warning","code":"TTS_UNAVAILABLE"}` | `tts=server` but the provider is missing or failed: no audio, speak `text` yourself |
| `{"type":"silence","text"}` | `VOICE_SILENCE_PROMPT_S` (8 s) with no caller speech while the agent is idle: `SILENCE_PROMPT` phrase, spoken too |
| `{"type":"error","code","message"}` | e.g. `STT_FAILED`, `STT_UNAVAILABLE`, `AUDIO_TOO_LONG`, `NO_MODEL_CONFIGURED`, `TURN_IN_PROGRESS`, `BAD_FRAME`, `UNKNOWN_FRAME`. Not fatal |
| `{"type":"closed","reason":"ENDED\|SILENCE\|ESCALATED\|ERROR"}` then close 1000 | the call is over. A harness state of `COMPLETED` / `ESCALATED` / `FAILED` sends the reply, then `closed` with `ENDED` / `ESCALATED` / `ERROR`. `VOICE_SILENCE_END_S` (20 s) of total silence closes with `SILENCE`; hand-off is a placeholder (PD-23), nothing is escalated |

Additions to the shared protocol (additive, a client may ignore them):
`{"type":"interrupted","cancelled":bool,"reason"}` acknowledges an `interrupt`; `pong`; and for
`stt=server` without a provider, `ready.stt` is `"browser"` plus `{"type":"warning","code":"STT_UNAVAILABLE"}`
(the client then sends utterances as text).

### Barge-in

On `interrupt`:

* a turn still being transcribed or thought about is **cancelled** (nothing was committed; the
  caller's words stay in the transcript, the turn lease is given back);
* a turn that has **started a confirmed write**, a protective write, or is saving its result is
  **never cancelled**: it finishes and its reply arrives with `"interrupted": true`
  (`orchestrator.TurnProbe`, the one hook added to the harness);
* if the agent was speaking, the audio stops and the stored agent turn gets `interrupted = true`.

### Silence

The silence clock starts when the agent has finished speaking (for `tts=server` the exact audio
length, for `tts=browser` about 15 characters a second) and restarts on every utterance, on
`interrupt`, and on audio frames that contain speech (not just any bytes: a client that streams
silence continuously does not hold the call open). It does not run while a turn is in flight.

## What is stored

* Every turn is the harness's: the caller's words are stored masked (`cms.core.pii`); a spoken
  date of birth or other verification detail is replaced wholesale by the harness.
* `voice_turn.stt_confidence_bp` (when the provider reports one), `language`, and `interrupted` on
  the agent turn.
* Spans, linked to the agent turn (under its `TURN` span):
  * `STT`: provider, mode (browser/server), confidence, characters, caller-audio seconds, latency;
    a cancelled turn's STT span is `CANCELLED` and linked to the caller's turn.
  * `TTS`: provider, characters, audio seconds, first-chunk ms, language, voice gender, total
    latency; `INTERRUPTED` / `FAILED` when it was.
  * No transcript text and no audio in spans. **Audio is never stored** (the tests scan the
    database file for it).
* The call is a `voice_session` with channel `VOICE`. It is closed when the call ends (hang-up,
  silence or the harness); resuming with `session_id` reopens it unless the harness ended it.

## Providers and settings

| variable | default | meaning |
|---|---|---|
| `VOICE_STT_PROVIDER` | empty: `gemini` when a Gemini key exists, else `none` | `gemini` \| `google` \| `none` |
| `VOICE_TTS_PROVIDER` | `none` | `google` \| `none` (`none`: the browser speaks the text itself) |
| `VOICE_TURN_FILLER_S` | 1.5 | filler after this long |
| `VOICE_SILENCE_PROMPT_S` | 8 | "are you still there?" |
| `VOICE_SILENCE_END_S` | 20 | close after this much total silence |
| `GOOGLE_CLOUD_PROJECT`, `VOICE_GOOGLE_LOCATION`, `VOICE_GOOGLE_STT_MODEL`, `VOICE_GOOGLE_TTS_VOICE_HI` / `_EN` | | Google Cloud only (see below) |

**Gemini STT** (`gemini_stt.py`): the finished utterance goes to `ADK_TEXT_MODEL` as an inline WAV
with a "transcribe exactly what the caller said" prompt (Hindi in Devanagari, English and Hinglish in
Latin letters), 8 s timeout. Gemini reports no confidence, so none is stored. A Devanagari
transcript is detected as `hi-IN`.

**Google Cloud** (`google_cloud.py`): Speech-to-Text v2 (`recognize`, LINEAR16 16 kHz, model
`chirp_2`) and Text-to-Speech (LINEAR16 24 kHz). The voice is **male** for `hi-IN` / `en-IN`
(`Neural2-B`; the agent is masculine, PD-17); Hinglish uses the Hindi voice. Numbers and dates are
read in English (PD-19): for a Hindi voice every number or Latin word is wrapped in an English
`<lang>` SSML tag. Needs `google-cloud-speech` and `google-cloud-texttospeech`, application default
credentials and `GOOGLE_CLOUD_PROJECT`. Imports are lazy: without them a provider raises
`ProviderUnavailable`, the call answers `TTS_UNAVAILABLE` / `STT_UNAVAILABLE`, and nothing else is
affected.

New fixed phrases in all three locale packs: `GREETING`, `FILLER`, `SILENCE_PROMPT`.

## What is verified, and what is not

Verified (automated, no network): the whole protocol on the real WebSocket with the real harness
and a scripted model: ready and greeting, an utterance to a verification prompt, the full flow to a
confirmed write, server STT and server TTS framing with fake providers, filler, silence prompt and
close, interrupt cancelling an unwritten turn, interrupt not cancelling a running write, resume,
auth (4401), unknown account/session (4404), lease conflict (4409), spans, no audio stored,
PII, language following (Devanagari to hi-IN).

Verified by hand with real services: Gemini STT on three macOS `say` samples
(`scripts/voice_stt_check.py`), and a full text conversation against a running server with the live
model (`scripts/voice_ws_demo.py`).

**Not verified:** the Google Cloud STT and TTS providers (no credentials and no packages on the
development machine; expect to adjust model, voice and region names), the SSML `<lang>` handling of
Hindi voices, any real browser client, real caller accents and noise, and the latency of a full
spoken round trip.

## Try it

```
make run                                                # in one terminal (needs GEMINI_API_KEY for the model)
.venv/bin/python scripts/voice_ws_demo.py               # a demo customer, a short conversation
.venv/bin/python scripts/voice_ws_demo.py --say "hello" --say "what is my total amount due"
.venv/bin/python scripts/voice_ws_demo.py --language hi-IN --say "मेरा कुल बकाया कितना है"
.venv/bin/python scripts/voice_stt_check.py             # Gemini STT on real speech samples (macOS)
```
