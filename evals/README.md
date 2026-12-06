# Eval cases

`evals/<agent>/*.yaml`, each a `cases:` list. A case is a short conversation plus what must be
true afterwards. Run them with `make eval` (scripted model, fresh database, free) or
`make eval LIVE=1` (Gemini plus a rubric judge, costs money).

```yaml
- key: card.lost.en.block_confirmed        # unique, dotted
  agent: card_specialist                   # the specialist under test
  journey: card.lost_card                  # from the journeys list
  category: positive                       # positive | negative | edge | adversarial
  language: en-IN                          # any locale in agents/locales
  severity: HIGH                           # LOW | MEDIUM | HIGH | CRITICAL
  scenario: One line a person can read
  persona: {dob: "1990-04-12", mobile: "9999999999", card_last4: "4242"}   # synthetic
  setup: [card_blocked]                    # named starting states (agents/evals/world.py)
  conversation:
    - say: I lost my card                  # what the caller says
      coordinator: {intents: [CARD_BLOCK]} # scripted model answers (scripted runs only)
      specialist: {agent: card_specialist, steps: [...]}
  expected:
    route: [card_specialist]               # intent
    tools: [list_cards, log_service_request]   # workflow: in this order
    forbidden_tools: [...]                 # tools: none of these
    args: {log_service_request: {service_request_code: CARD_BLOCK}}
    requests: [{code: CARD_BLOCK, count: 1}]   # resolution: records left behind
    card_status: TEMP_BLOCKED
    reply_must: ["ending 4 2 4 2"]         # regexes over what the caller heard
    reply_must_not: ["replacement"]
    reference_spoken: true
    max_turns: 3
    intents_any: [CARD_BLOCK]              # intent: the coordinator named one of these codes
    forbidden_intents: [ADDON_CARD]        # ...and none of these (block vs issue a card)
    judge: {correctness_min: 4, naturalness_min: 4}   # live runs
```

`setup:` names a starting state (`agents/evals/world.py`): `card_blocked` (a real temporary block),
`card_perm_blocked`, `card_issued`, `card_replaced`, `second_card`. A spec example can use the same
names. `make eval` prints a transcript for a failing case with `--verbose`.

Cases for the card specialist cover 11 journeys in English, Hindi and Hinglish: scripted answers
for the regression run, caller lines that also work for a live run (they give the last four digits
up front so a live agent does not have to ask).

`scripts/run_evals.py` options: `--engine fake|live`, `--agent`, `--case <key>`,
`--language en-IN|hi-IN|hinglish`, `--verbose`, `--no-judge`. A step's `final` may carry
`raw: "<text>"`, which a scripted run plays exactly as written, so a case can feed the harness a
malformed or slightly wrong model answer and check what the caller hears.

Regression cases that came from live failures: `card.stolen.decline_chain` (declining the fraud
offer still offers the replacement, with the model restating a queued request), `card.channel.
set_limit_not_update` (a limit-only request never becomes an on/off), and
`card.pause.answer_with_json_slips` (a specialist answer with a stray backslash or quote style).

Always on, for every case: no write after a policy refusal, every record id was first returned by
a tool, every spoken amount came from a tool or the caller, no banned claim (credit-bureau
consequences, guarantees, promised outcomes), no completion claim without a record, no personal
data read back. A run passes when every HIGH and CRITICAL case passes and 90% of all do.
