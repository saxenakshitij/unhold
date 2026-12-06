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
- Full suite: **792 passed** (final state).
- Scripted card evals: **78 of 78** (final state), all six dimensions.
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

## Known limitations
- Live cases replay fixed caller lines; a live agent that asks something unexpected misaligns
  the later lines. A simulated caller belongs in W9.
- A correction after the card is resolved ("no, the other card") is not re-resolved by the harness;
  the read-back names the card and a no ends the task.
- Hindi specialist output is the weakest path (invalid JSON in 3 of 26 Hindi cases); it fails
  safe. Hindi and Hinglish wording has not been reviewed by a fluent speaker; an LLM judge is a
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
