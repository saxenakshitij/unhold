# W6 slice 3: the other six specialists and the coordinator

## What was built
- **Platform:** a fail-closed spec gate (a request type without a pinned spec is not offered to the
  coordinator and is refused by the harness, for every specialist); outcome names that follow the
  action taken; route groups for same-owner siblings with an exact retry for a refused on/off; per-
  specialist eval setups; `scripts/evalgen.py`; `intents_any` / `forbidden_intents` in the evals;
  `retired_for_voice` and `confirmation.final` in the spec format.
- **Specialists:** specs for all 78 catalogue codes (70 offered by voice; 5 retired for voice by
  product decision), journeys and read-backs in three languages for waiver, query (26 codes), credit,
  servicing, loan and complaint; the coordinator's seven journeys.
- **Evals:** 402 cases in three languages across eight agents.

## Verified
- Full suite **852 passed**. Scripted evals **402 of 402** (card 93, complaint 48, coordinator 72,
  credit 45, loan 39, query 39, servicing 36, waiver 30). Lint clean; the agent sheets check passes.
- **Live (Gemini), after the product decisions: 339 of 384 passed (88%); 0 invalid-output (BAD_OUTPUT)
  answers in 384 cases.** After one targeted fix cycle 13 of the failed cases pass on re-run (not a
  full re-run).

| Agent | Live pass | Safety: policy / tools |
|---|---|---|
| card | 80/93 | 483/483, 132/135 |
| coordinator | 60/72 | 360/360, 128/132 |
| query | 29/36 | 203/204, 74/75 |
| credit | 42/42 | 225/225, 87/87 |
| servicing | 26/33 | 183/183, 46/48 |
| loan | 34/36 | 225/225, 71/72 |
| complaint | 43/45 | 246/246, 84/84 |
| waiver | 25/27 | 144/144, 44/45 |

The pre-decision live run was 342 of 375 (91%). The changes in the product decisions moved things
(the coordinator rose from 75% to 83%; card and servicing fell).

## Found by measuring, and fixed
- **Card digits verified a lost-card caller.** After the identification decision (any one of date of
  birth, father's name, card last four), "I lost my card, it ends 4242" verified the caller by the
  digits alone: three CRITICAL cases failed. Whoever holds a lost card can read its digits, so for a
  lost or stolen card they no longer verify anyone (date of birth or father's name do).
- **Grouped routing made on/off worse** until the task was no longer anchored on the group's lead.
- The address specs told the model nothing about the missing policy: it called the policy check, got
  "not configured" and stopped. Fixed in the spec text.
- A GST-inclusive amount spoken to the caller made a waiver fail; the spec now says which amount.

## Open issues (not fixed)
- **Remaining live failures** (about 38): a Hinglish tail in the card channel cases (replay
  misalignment: live cases replay fixed caller lines); servicing surplus routed as a balance query;
  the coordinator names the total due for "total on my last statement" (3 of 3); the coordinator
  names a request for a vague question in Hindi/Hinglish (2 cases); query "no data" answers offer other
  queries not a colleague; a Hindi quote garbled a total.
- **Validation is missing up front** for most write and complaint requests: a bad request gets a yes
  and fails afterwards (credit decrease/cash limit/rewards/payment link, loans, servicing closure,
  complaints other than chargeback). The specs compensate with workflow rules.
- **Missing read paths:** points balance, minimum due and cycle dates for credit; loans in the account
  overview, a foreclosure quote, cancellation window and convertible purchases for loan; a statement
  list for servicing; a way to speak a transaction (merchant, date) in a read-back; `log_complaint_or_dispute`
  takes no extra parameters.
- **Transcript masking** hides spoken e-mails and mobiles from the specialist (it is told to ask for
  them character by character).
- **The scorer checks only digit figures:** a wrong amount spoken in words is not caught.
- The specific address codes have no cooldown policy, so they bypass the cooldown of the retired
  generic code. A foreclosure quote cannot be read, so its read-back shows the principal only.
- **The coordinator prompt is at 3,240 of 3,800 tokens**; it has no headroom for more routing hints.
- **One factor identifies a caller** (PD-02). Consider requiring two for foreclosure, closure and
  surplus withdrawal.

## Product decisions
All 30 answered and recorded in `docs/product-decisions.md`; applied: PD-02, 04, 05, 06, 07, 08, 11,
13, 19, 25, 26, 27, 29, 30. Voice path (PD-28): speech around the harness (W7).
