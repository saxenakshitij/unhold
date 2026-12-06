# Request specifications

One YAML file per catalogue code in `requests/`, checked against `request_spec.schema.json`.
A specification is what a specialist works from: the problem the customer is solving, what
must be true first, what to collect and where from, the ordered workflow, the decision rules,
what is read back, which tool and service execute it, and how each outcome is worded.

It **guides** the agent. It is never the authority: `ServiceRequestService.validate`, the policy
engine and the CMS decide. The tests check every spec against them:

* the spec asks for at least the catalogue's parameters;
* every tool it names exists and is on the owning agent's allow-list;
* every policy check it names exists;
* every `examples.valid` set of parameters passes the real validation and every
  `examples.invalid` one fails with the stated error;
* its read-back template and outcome phrases exist, with matching placeholders, in every locale.

Specs are code-owned like tool contracts: change one in the same commit as the validation it
describes. `make reset` publishes them to `request_spec` (one row per content hash); an agent
version pins the hashes it was released with, so an edit reaches callers only through a new
version, an evaluation run and a second approver. `COVERAGE_COMPLETE` in
`cms/domain/request_specs.py` turns a missing spec into a release blocker once all are written.

**Journeys.** `journeys/<agent>.yaml` lists the real customer problems each specialist must
solve, with what callers say in English, Hindi and Hinglish, how to tell them apart, what must
and must not happen, and the expected outcome. They are written first; every spec names the
journeys it serves and every journey has eval cases in all three languages. A test refuses a
spec that names a journey that does not exist and a journey no spec serves.

**Read-backs.** A spec's `confirmation` names a template in `agents/locales/<language>/
readbacks.yaml` and the values that fill it. `render: effect` is computed, never written: the
harness evaluates the same policy the request will go through and says "takes effect straight
away" or "needs approval from our team, usually within 2 days" accordingly. `variants` choose
between wordings (pause vs turn back on, a limit vs access). A request that cannot be filled
completely cannot be put to the caller.

**Early validation.** On the voice path `ServiceRequestService.validate` is strict: a request
that could never run (an unblock with nothing to lift, a card on another account, a channel
that does not exist, a per-transaction limit above the daily one) is refused when it is raised,
not after the caller has agreed or a team has approved. The API route keeps its older, looser
shapes.

**Which card.** A request whose spec needs a card (`card_id` from `list_cards`, not optional) does
not leave the card to the specialist. When the caller has said the last four digits, the harness
looks the card up through the same tool checkpoint and hands the result over; with no digits it
asks once; with no match or several it asks. See `docs/reports/w6-slice2-card-specialist.md`.

**Values the caller must state.** A required field can be marked `must_be_stated` with an
`if_not_stated` message. It is for choices the agent must never assume, such as the on/off of a
channel. The tool checkpoint refuses the request (`NOT_STATED`) unless the caller's own words on
this call contain a cue (`lexicon.mentions_on_off`, in English, Hindi and Hinglish), and returns
the message to the specialist ("only limits were asked: use CHANNEL_LIMIT_SET, otherwise ask whether
it should be on or off"). The enforcement is deterministic; the prompt only tells the model why.

Field reference: see the schema. Placeholders in examples (`{card_id}`) are filled from the
test account.
