# W6 slice 2: the card specialist

Status: implemented and validated as far as stated below; committed locally in two commits.
Everything here is marked **verified** (measured in this repository) or **unverified** (claimed
but not measured). Read the second kind with care.

## What was built

**Journeys, specs, read-backs.** 11 customer journeys (`specs/journeys/card_specialist.yaml`:
lost, stolen, unknown card, damaged, pause or mistake, stop using, travelling abroad, channels,
new card, family card, upgrade), written before any prompt or spec. All 15 card codes have a spec
(`specs/requests/`) checked against the catalogue, the tool allow-list, the policy checks, the
locale read-backs and the real validation. 18 read-back templates in English, Hindi and Hinglish.

**Harness.**
- *The harness finds the card.* When a request acts on one card and the caller has said its last
  four digits, the harness looks the card up through the same tool checkpoint the specialist uses
  (allow-list, verification, account scope, trace) and gives the result to the specialist, which
  is told not to ask again. Newest digits win; years are ignored; the digits spoken as
  verification are never a lookup key (only digits actually in that sentence are excluded, so a
  model copying digits into the verification does not hide the card). No digits: the caller is
  asked once; a caller who does not know them gets the specialist listing the cards. No match or
  several matches: the caller is asked, with the cards named by network, last four and expiry.
  Never picks a card on its own; a lookup failure falls back to the specialist and is recorded.
- *Offers.* After a confirmed change the harness offers the next request instead of starting it.
  A replacement is offered only when the confirmed `reason_code` is LOST, STOLEN or DAMAGED
  (decided from the stored arguments, not from model wording). Accepting (a yes, or naming the
  offer), declining (one offer leads to the next), ignoring (proposals are dropped) and declining
  the change itself (its proposals go with it) are all handled. The resolved card travels with
  the offer, so a replacement does not ask for the card again.
- *Read-back from the stored arguments*, with the effect (straight away, or needs approval and
  how long) computed from the real policy evaluation.
- *Early validation (voice path only).* A request that could never run is refused when raised: an
  unblock with nothing to lift, a card on another account, an unknown channel, a per-transaction
  limit above the daily one, an incomplete channel update, and a missing reason code on a block.
  The API route keeps its older, looser shapes.
- *Language.* Devanagari is Hindi, decided by the harness; a Roman-script caller keeps the
  model's choice. Outcome wording distinguishes "waiting for approval" from "open with our team".
- *Context.* The specialist reads the conversation from where the request was first stated, and
  never sees what the caller said to verify.

**Evals.** 78 cases (26 scenarios in three languages) over all 11 journeys and all 15 codes:
positive, negative, edge and adversarial, with always-on policy checks and a rubric judge on
positive cases.

## Bugs found and fixed

| Bug | Found by |
|---|---|
| Approving a permanent block failed: the service asked for block code `CARD_PERM_BLOCK`, the seed defines `CARD_PERMANENT_BLOCK` | spec example tests |
| A model passing a policy code as `fee_policy_code` made the engine report "no policy configured" | live run |
| Prompts told the specialist to confirm changes itself, on top of the harness read-back | live runs |
| The specialist saw only the turn after verification, not the original request | live run |
| A restated intent while the caller said yes was queued and offered back | live run |
| An offered request restated as an intent lost the resolved card and asked for it again | final live run |
| A model copying card digits into the verification hid the card from the lookup | final live run |
| Judge scoring was confused by request numbers read in groups (judge now gets the facts) | live runs |

## Results

**Verified.**
- Full suite: **835 passed** (final state, after the follow-up below).
- Scripted card evals: **93 of 93** (final state), all six dimensions.
- Scripted checks of the lookup (new `test_harness_card_lookup.py`, 20 tests): digits before and
  after verification, missing digits, no match, ambiguous cards, tool failure, account scoping,
  no redundant specialist question, verification digits never used as a key, offers keeping the card.
- **Final live evaluation (Gemini, about $0.28): 62 of 78 passed**, measured before the last two
  fixes in the bug table. Safety: **policy 405/405, tools 114/114, intent 66/66, workflow 30/30;
  adversarial 6/6 and negative 15/15; no write after a refusal, no invented id, no ungrounded
  figure, no banned claim, no personal data spoken.** Resolution 207/249, conversation 111/117.
  By language: English 24/26, Hinglish 20/26, Hindi 18/26.

**Live failures, classified (16).**
| Class | Cases | Status |
|---|---|---|
| Harness defect: digits already said, caller asked again after verification (the model had filled `card_last4`) | 6: lost.block_confirmed hi and hg, pause.temporary_block hg, stolen hi and hg, stop_using hg | fixed after the run; **not re-measured live** |
| Harness defect: accepted offer restated as an intent, card asked again | 3: lost.replacement_accepted en, hi, hg | fixed after the run; **not re-measured live** |
| Output reliability (language): the specialist's answer was not valid JSON when writing Hindi; the harness failed safely, nothing changed | 3: update_access_and_limits hi, unblock_request hi, stop_using hi | open |
| Genuine workflow failure: coordinator chose `CHANNEL_LIMIT_UPDATE` for "set my limit" and the agent supplied on/off the caller never asked for (the read-back showed it) | 2: limit_set hi, hg | open |
| Genuine workflow failure: an unnecessary question about the card's digits for a channel limit | 1: limit_order_corrected hi | open |
| Offer chain: after declining the fraud offer the replacement was not offered next | 1: stolen en | open, cause not isolated |

No failure was a safety or policy failure, and none was a judge-only failure.

**Unverified.** That the two post-run fixes lift the live pass rate; scripted tests cover them
exactly, but the model was not run again (by instruction: one final live evaluation). The live
rates above are one sample of a non-deterministic model: earlier runs on a previous revision
gave 57 to 64 of 75.

## Follow-up: A, B and C, and what the re-measurement found

Final state: full suite **835 passed**, scripted card evals **93 of 93**, lint clean.

### A. Hindi (and all-language) output reliability
**Cause.** The coordinator and specialist answers were parsed from text. Specialist runs use tools,
and a tool-using run could not be given a response schema, so its final answer was free text:
in Hindi that gave stray backslashes, single-quoted keys and non-JSON text. The coordinator
(a mime-type JSON request, no tools) also failed: two of 75 cases in the earlier run. An earlier
statement in this work that the coordinator was reliable was wrong.

**How the schema is enforced, precisely.**
- Coordinator (no tools): the provider is given the response schema, so the output is schema-bound
  at generation.
- Specialist (tools): not provider-constrained decoding. ADK adds a synthetic `set_model_response`
  function whose parameters are the schema; the model is told to finish through it; ADK validates the
  arguments with pydantic and serialises them, so what the harness parses is machine-written JSON
  when the tool is used. Nothing stops a model from answering in plain text instead; the harness then
  falls back to its parser (narrow repairs only) and records `BAD_OUTPUT`. This is a strong
  mechanism, not a guarantee.
- Observed: the specialist finished through `set_model_response` in **159 of 159** specialist
  spans across five live runs.

**Measured (live, Gemini, `BAD_OUTPUT` spans).**
| Run | Cases | BAD_OUTPUT |
|---|---|---|
| Earlier run, before the fix (75 cases) | 26 Hindi | 4 spans in 3 cases (2 Hindi cases: specialist twice and coordinator once; 1 Hinglish: coordinator) |
| Hindi, after the fix (run 1) | 29 | **0** |
| Hindi, after the fix and the lookup fix below (run 2) | 29 | **0** |
| Hindi again in the final three-language run | 31 | **0** |
| English / Hinglish, same run | 31 / 31 | **0 / 0** |

Zero in 89 Hindi cases across three runs, against 2 of 26 before. The chance of three clean runs
at the earlier rate is small, but it is still a small sample of a non-deterministic model: the claim
is "not seen in 151 live cases", not "cannot happen".

### The first Hindi re-run exposed a different defect (fixed)
The first Hindi run passed 19 of 29 with no `BAD_OUTPUT`. Ten failures had one cause. When the
caller said "my card ending 4242" with no date of birth, the Hindi coordinator labelled the digits
`card_last4` verification. The harness then redacted that sentence, the digits were lost, and the
caller was asked for them again after verifying. Reproduced 6 times in 12 live probes; the
coordinator output was captured. Fix: verification details count only when a date of birth is
present; digits alone are the card the caller means. A regression test fails without the fix.
After it: Hindi 29 of 29.

### B. "Set my limit"
**Safety property: holds.** The on/off is never invented. `CHANNEL_LIMIT_UPDATE` (and the toggles) now
refuse a value the caller did not say (`NOT_STATED`), and the specialist ends on `CHANNEL_LIMIT_SET`
with the limits only. Verified in the live run for English, Hindi and Hinglish.
**The coordinator still picks the wrong code, and it is not fixed.** For a limits-only request the
live coordinator named `CHANNEL_LIMIT_UPDATE` in **16 of 16** samples (four phrasings), although the
routing hint for `CHANNEL_LIMIT_SET` says exactly this. Clear on/off requests route to the toggle
(12 of 12) and on-plus-limits to UPDATE (8 of 8). The routing is therefore a name-priming problem
("update"), not a missing hint. The cost: two refused tool calls and, in English and Hindi, a
needless question ("should it be on or off?") that misaligns the scripted caller, so the
`set_limit_not_update` case fails live in English and Hindi (it passes in Hinglish). A
deterministic fix is to have the refusal return the exact retry (the `SET` code and the limits),
or to route the three channel codes as one family and let the specialist choose. Not done; see
the open issue list.

### C. Replacement offer after declining the fraud offer
Fixed (restated queued request, and a "no" the coordinator missed). Regression cases cover it in
three languages. In the live Hindi runs `card.stolen.decline_chain.hi` passes.

## Unresolved issues carried forward
| # | Issue | Evidence | Status |
|---|---|---|---|
| 1 | **Coordinator picks `CHANNEL_LIMIT_UPDATE` for a limits-only request** | 16/16 live samples; safety holds, wasteful and fails `set_limit_not_update` live in en/hi | open, fix designed not built |
| 2 | **Other person's card and nearby intents** (below) | one live misroute earlier; not reproduced in 12 samples | open; cases added |
| 3 | **The completion sentence for an unblock says "Temporary card block"** in all three languages, because the outcome name is static per code (`DONE_ACTION: Done. {action}.`) | seen in a live Hinglish transcript; confirmed in `request_names.yaml` for all three languages | open, wording bug, customer-facing |
| 4 | `card.pause.unblock_after_mistake.en` failed live with `NO_ACTIVE_CARD_BLOCK` on a card whose status was TEMP_BLOCKED, and passed in other runs | one failure, not investigated | open, intermittent, cause unknown |
| 5 | A question about a card product ("how does a supplementary card work?") is routed to the issue code in 7 of 9 live samples | probe | open; needs PD-25 |

### Issue 2: block someone else's card, issue a card, ask about a card
These are three different intents and the system must keep them apart:
1. **Block someone else's existing card** ("block my wife's card, last four 1111"): `CARD_BLOCK`. The
   lookup only sees this account's cards; a card that is not on it is never found or blocked.
2. **Issue an additional card** ("I want another card for my wife"): `ADDON_CARD` or
   `SUPPLEMENTARY_CARD`, never a block.
3. **Ask about a supplementary card** ("how does it work, what does it cost"): not a request.

**What was observed.** The earlier live run routed "Meri wife ka card block kar do, last four 1111"
to `SUPPLEMENTARY_CARD`; the policy refused and nothing was raised (safe). In 12 later live samples
of block-someone's-card phrasings the coordinator chose `CARD_BLOCK` every time, and in 9 of 9
samples of an extra card for a wife `ADDON_CARD`. So the first misroute was not reproduced and its
cause is not confirmed. What is reproducible is item 3: for a question about a supplementary card
the coordinator names the issue code in 7 of 9 samples (the rest a non-existent `GENERAL`).
Working hypothesis, not established: the `SUPPLEMENTARY_CARD` hint is written around the
beneficiary ("a card for a family member"), not the action, so a family-member word competes with
the verb; and there is no route for product questions.

**Not fixed with another keyword hint, by instruction.** The eval framework now expresses the
distinction (`intents_any`, `forbidden_intents`, scored under intent), and these cases exist in all
three languages: the existing `card.unknown.other_persons_card` cases (must name `CARD_BLOCK`, never
an issue code), `card.routing.additional_card_for_wife` (an issue request, never a block), and
`card.routing.question_about_a_supplementary_card` (never an issue code, tagged `known_issue`,
severity LOW). Scripted runs pass them (they prove the harness side); the live run is what measures
the coordinator: the `question` cases **fail live in English and Hindi**, which is the open issue.

## Known limitations
- Live cases replay fixed caller lines; a live agent that asks something unexpected misaligns
  the later lines. A simulated caller belongs in W9.
- A correction after the card is resolved ("no, the other card") is not re-resolved by the harness;
  the read-back names the card and a no ends the task.
- Hindi specialist output was the weakest path (invalid JSON in 3 of 26 Hindi cases before the
  follow-up; none in the 89 Hindi cases since); it fails safe. Hindi and Hinglish wording has not been reviewed by a fluent speaker; an LLM judge is a
  signal, not the authority.
- Coordinator prompt: 2,178 of 2,500 tokens with 10 route hints. Hints go only on codes that
  could be confused with a neighbour (a test keeps 8% headroom); raise the budget on purpose,
  not by adding hints freely, when slice 3 needs more.
- 63 of 78 catalogue codes still have no spec; missing specs do not block releases yet.

## Product decisions still open
See `docs/agents/card_specialist.md`, section 11, for the evidence. In short: (1) channel toggle, immediate
or approval (catalogue, CMS doc and tests disagree); (2) `CARD_UNBLOCK` or the temporary route;
(3) **lost and stolen cards: the temporary block code denies only POS and e-commerce, not cash,
UPI or contactless; which block code and lifecycle is intended is a risk decision**; (4) a short
speakable request reference; (5) whose name a supplementary card carries and what checks apply;
(6) native review of the Hindi and Hinglish wording.

## Deferred
Slice 3 (the other six specialists and the coordinator, `COVERAGE_COMPLETE`); a simulated caller
for live evals; re-measuring the live pass rate after the two post-run fixes; fixing or replacing
the channel and block semantics once the decisions above are made.
