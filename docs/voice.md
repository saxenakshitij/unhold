# The voice layer (W7)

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
