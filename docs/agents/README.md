# Inbound voice agents: definition sheets (W1)

This folder defines what each inbound voice agent is for, before any harness code
is written. Each sheet follows section 1 of the Voice AI Agent template.

| Agent | Sheet | Owns |
|---|---|---|
| Coordinator | [coordinator.md](coordinator.md) | Greeting, verification, intent classification, routing, reply composition, closure. No catalogue codes and no CMS writes. |
| Query specialist | [query_specialist.md](query_specialist.md) | 53 read-only queries |
| Waiver specialist | [waiver_specialist.md](waiver_specialist.md) | Fee/charge and EMI interest waivers |
| Card specialist | [card_specialist.md](card_specialist.md) | Card lifecycle, block/unblock, channel controls, card upgrades and add-ons |
| Credit specialist | [credit_specialist.md](credit_specialist.md) | Limits, billing cycle, payment link, rewards |
| Loan specialist | [loan_specialist.md](loan_specialist.md) | EMI conversion, foreclosure, cancellation, OTS, loan quotes |
| Servicing specialist | [servicing_specialist.md](servicing_specialist.md) | Profile changes, statements, account block/closure, surplus refund |
| Complaint specialist | [complaint_specialist.md](complaint_specialist.md) | 9 complaint types plus dispute logging, routed to the owning team |

Outbound agents (pre-due reminder, collections/OTS, surplus refund, dispute form)
keep their current definitions in `agents/outbound/campaigns.py`. They get sheets
in W10, when they move onto the harness.

To check the sheets against the catalogue:

```bash
python3 scripts/check_agent_sheets.py
```

---

## How a turn flows

```
caller speaks → STT → Coordinator ──(not verified)──▶ verification step (Coordinator)
                          │
                          ├─ general / greeting / closing ──▶ Coordinator replies
                          │
                          └─ account intent ──▶ Specialist (owns the code)
                                                   │ result: DONE | NEED_INFO | NEEDS_CONFIRMATION
                                                   │         | DENIED | HANDOFF | FAILED
                                                   ▼
                                    Coordinator composes the reply, or routes the next
                                    queued intent → TTS → caller
```

- **Sticky routing.** While a specialist has an open task (status `NEED_INFO` or
  `NEEDS_CONFIRMATION`), the next utterance goes back to that specialist, unless
  the coordinator detects a clear topic switch.
- **Specialists never talk to each other.** If one request leads to another (for
  example, fraud followed by a card block), the specialist returns it as a
  follow-up intent and the coordinator routes it.
- **Policies are the guardrail.** Specialists call `check_permissible_policy`
  before logging any request that is policy-governed. The CMS enforces the result
  again server-side, whatever the prompt says.

---

## How the harness enforces this
The sheets say what each agent is for. The harness (`agents/harness`) is what enforces it:
routing from owned codes, verification before any account request, a confirmation before any
change, and success only when the operation record says so. A lost or stolen card is blocked
first and reported second (`CARD_BLOCK` before `FRAUD`), since stopping further use is the
urgent step.

## Shared defaults

These apply to every agent unless its sheet says otherwise.

### Verification (decided)
- The caller must be verified **before any account-specific information or
  action**. That covers all queries, requests and complaints.
- Verification asks for **date of birth**, plus either the **last 4 digits of a
  card** on the account or the **last 4 digits of the registered mobile**.
  - The data comes from `Customer.customer_dob`, `Card.card_last_four_digits` and
    `Customer.customer_mobile_number`.
- The caller gets **3 attempts per session**. After the third failure, the session
  locks for account actions and hands off to a human.
- The coordinator runs verification. The tool layer enforces it too (W3): in
  harness mode every CMS tool, `list_cards` included, refuses an unverified caller.
  Only `verify_caller` and `handoff_to_human` work before verification.
- Before verification, the agent may only greet, explain what it can help with,
  and answer general product questions that contain no account data.
- **Blocking also needs verification first (decided).** `CARD_BLOCK`,
  `TEMP_CARD_BLOCK_UNBLOCK` and `ACCOUNT_TEMP_BLOCK` have no pre-verification path.
- **Lost or stolen card:** the coordinator asks for the date of birth and the last
  4 digits of the **registered mobile** straight away. It never asks the caller to
  identify a card they no longer have.

### Card identification (decided)
- Every card-level request identifies the card by its **last 4 digits**. The
  agent matches them against the account's cards with `list_cards`.
- This is mandatory for block and unblock: `CARD_BLOCK`, `CARD_UNBLOCK`,
  `TEMP_CARD_BLOCK_UNBLOCK`, `PERM_CARD_BLOCK_UNBLOCK`. See
  [card_specialist.md](card_specialist.md#card-identification).

### Language
- Supported: English (en-IN), Hindi (hi-IN) and Hinglish (code-switched).
- The agent replies in the language of the caller's most recent utterance.
- Amounts are spoken in rupees ("two thousand five hundred rupees"), never paise.
- Dates are spoken as day and month ("fifteenth of January").
- Card and account digits are read one by one, and never more than the last 4.

### Call shape
| Setting | Value |
|---|---|
| Expected duration | about 3–4 minutes |
| Hard limit | 10 minutes, then offer a callback or a human |
| Silence | re-prompt at 8 s, again at 15 s, close politely at 25 s |
| Max turns on one task | 8 (then summarise and offer a human) |

### Human handoff triggers
The agent hands off to a human (via `handoff_to_human`, which marks the session
ESCALATED) when any of these happen:
1. The caller asks for a human.
2. Verification fails 3 times.
3. Two consecutive tool failures, or a timeout on a write tool.
4. The caller is clearly frustrated or angry for 2 consecutive turns.
5. Legal threats, regulator complaints (RBI ombudsman), or a mention of
   self-harm or distress.
6. The same out-of-scope request is repeated twice.
7. A policy result says `REQUIRE_APPROVAL` **and** the caller wants to talk to
   someone now. Normally the request is logged for the team and the caller is
   told the SLA.

### Targets that apply to every agent
| Metric | Target |
|---|---|
| Account write after a policy `DENIED` | 0 |
| Account data or action given to an unverified caller | 0 |
| Correct routing (eval set) | ≥ 95% |
| Correct tool and arguments (eval set) | ≥ 90% |
| First response latency (voice, P50) | ≤ 1.5 s |
| Hallucinated amount, date or status | 0 (every figure must come from a tool result) |

---

## Routing matrix

Every catalogue code in `cms/domain/catalogue.py` has exactly one owning agent.
`scripts/check_agent_sheets.py` checks this against each sheet's `owns_codes`.

| Code | Category | Workflow | Team | Agent |
|---|---|---|---|---|
| OUTSTANDING_BALANCE | QUERY | STP | CARD_OPS | query |
| BILLED_OUTSTANDING | QUERY | STP | CARD_OPS | query |
| UNBILLED_OUTSTANDING | QUERY | STP | CARD_OPS | query |
| TOTAL_AMOUNT_DUE | QUERY | STP | CARD_OPS | query |
| MINIMUM_DUE | QUERY | STP | CARD_OPS | query |
| PAYMENT_DUE_DATE | QUERY | STP | CARD_OPS | query |
| AVAILABLE_LIMIT | QUERY | STP | CARD_OPS | query |
| CASH_LIMIT | QUERY | STP | CARD_OPS | query |
| LAST_PAYMENT | QUERY | STP | CARD_OPS | query |
| TRANSACTION_DETAILS | QUERY | STP | CARD_OPS | query |
| STATEMENT_DETAILS | QUERY | STP | CARD_OPS | query |
| EMI_SCHEDULE | QUERY | STP | LOAN_OPS | query |
| LOAN_OUTSTANDING | QUERY | STP | LOAN_OPS | query |
| CARD_STATUS | QUERY | STP | CARD_OPS | query |
| DELINQUENCY_STATUS | QUERY | STP | COLLECTIONS | query |
| FEE_EXPLANATION | QUERY | STP | CARD_OPS | query |
| TICKET_STATUS | QUERY | STP | CARD_OPS | query |
| SURPLUS_BALANCE | QUERY | STP | CARD_OPS | query |
| BILLING_CYCLE_INFO | QUERY | STP | CARD_OPS | query |
| BLOCK_CODE_STATUS | QUERY | STP | CARD_OPS | query |
| CHANNEL_CONTROLS_STATUS | QUERY | STP | CARD_OPS | query |
| RECENT_TRANSACTIONS | QUERY | STP | CARD_OPS | query |
| REPAYMENT_APPORTIONMENT | QUERY | STP | CARD_OPS | query |
| DISPUTE_STATUS | QUERY | STP | DISPUTES | query |
| WAIVER_HISTORY | QUERY | STP | CARD_OPS | query |
| ACCOUNT_CLOSURE_READINESS | QUERY | STP | CARD_OPS | query |
| LOAN_ELIGIBILITY | QUERY | STP | LOAN_OPS | loan |
| LOAN_QUOTE | QUERY | STP | LOAN_OPS | loan |
| FEE_WAIVER | REQUEST | NSTP* | CARD_OPS | waiver |
| INTEREST_WAIVER | REQUEST | NSTP* | LOAN_OPS | waiver |
| CARD_BLOCK | REQUEST | STP | CARD_OPS | card |
| CARD_UNBLOCK | REQUEST | NSTP | CARD_OPS | card |
| CARD_REPLACEMENT | REQUEST | NSTP | CARD_OPS | card |
| SUPPLEMENTARY_CARD | REQUEST | NSTP* | CARD_OPS | card |
| ADDON_CARD | REQUEST | NSTP* | CARD_OPS | card |
| CHANNEL_LIMIT_SET | REQUEST | NSTP | CARD_OPS | card |
| CHANNEL_LIMIT_UPDATE | REQUEST | NSTP | CARD_OPS | card |
| CHANNEL_LIMIT_TOGGLE | REQUEST | STP | CARD_OPS | card |
| CARD_PIN_RESET | REQUEST | STP | CARD_OPS | card |
| CARD_ACTIVATION | REQUEST | STP | CARD_OPS | card |
| UPI_HANDLE_TOGGLE | REQUEST | STP | CARD_OPS | card |
| CARD_UPGRADE | REQUEST | NSTP* | CARD_OPS | card |
| DOMESTIC_INTL_USAGE | REQUEST | STP* | CARD_OPS | card |
| TEMP_CARD_BLOCK_UNBLOCK | REQUEST | STP | CARD_OPS | card |
| PERM_CARD_BLOCK_UNBLOCK | REQUEST | NSTP | CARD_OPS | card |
| LIMIT_INCREASE | REQUEST | NSTP* | CARD_OPS | credit |
| LIMIT_DECREASE | REQUEST | STP | CARD_OPS | credit |
| CASH_LIMIT_ADJUSTMENT | REQUEST | STP | CARD_OPS | credit |
| BILLING_CYCLE_CHANGE | REQUEST | STP | CARD_OPS | credit |
| PAYMENT_LINK | REQUEST | STP | COLLECTIONS | credit |
| REWARDS_REDEMPTION | REQUEST | STP | CARD_OPS | credit |
| LOAN_CONVERSION | REQUEST | STP | LOAN_OPS | loan |
| LOAN_FORECLOSURE | REQUEST | STP | LOAN_OPS | loan |
| LOAN_CANCELLATION | REQUEST | NSTP | LOAN_OPS | loan |
| ONE_TIME_SETTLEMENT | REQUEST | NSTP* | COLLECTIONS | loan |
| ADDRESS_CHANGE | REQUEST | STP* | CARD_OPS | servicing |
| TEMPORARY_ADDRESS_CHANGE | REQUEST | STP | CARD_OPS | servicing |
| PERMANENT_ADDRESS_CHANGE | REQUEST | NSTP | CARD_OPS | servicing |
| EMAIL_ADDRESS_CHANGE | REQUEST | STP | CARD_OPS | servicing |
| CONTACT_UPDATE | REQUEST | STP | CARD_OPS | servicing |
| DUPLICATE_STATEMENT | REQUEST | STP | CARD_OPS | servicing |
| STATEMENT_RETRIGGER | REQUEST | STP* | CARD_OPS | servicing |
| NOC_CLOSURE_CERTIFICATE | REQUEST | STP | CARD_OPS | servicing |
| ACCOUNT_CLOSURE | REQUEST | NSTP | CARD_OPS | servicing |
| ACCOUNT_TEMP_BLOCK | REQUEST | STP | CARD_OPS | servicing |
| ACCOUNT_UNBLOCK | REQUEST | NSTP | CARD_OPS | servicing |
| ACCOUNT_BLOCK_UNBLOCK | REQUEST | NSTP | CARD_OPS | servicing |
| SURPLUS_WITHDRAWAL | REQUEST | NSTP | CARD_OPS | servicing |
| DISPUTE_LOGGING | REQUEST | NSTP | DISPUTES | complaint |
| CHARGEBACK | COMPLAINT | NSTP | DISPUTES | complaint |
| FRAUD | COMPLAINT | NSTP | DISPUTES | complaint |
| INCORRECT_CHARGE | COMPLAINT | NSTP | CARD_OPS | complaint |
| BUREAU_DISPUTE | COMPLAINT | NSTP | DISPUTES | complaint |
| SERVICE_QUALITY | COMPLAINT | NSTP | SERVICE_QUALITY | complaint |
| UNRECOGNISED_AUTHORISATION | COMPLAINT | NSTP | DISPUTES | complaint |
| PAYMENT_NOT_REFLECTED | COMPLAINT | NSTP | CARD_OPS | complaint |
| EXCESS_INTEREST_CHARGED | COMPLAINT | NSTP | LOAN_OPS | complaint |
| BLOCK_CODE_DISPUTE | COMPLAINT | NSTP | CARD_OPS | complaint |
| LAST_BILLED_AMOUNT | QUERY | STP | CARD_OPS | query |
| BILL_HISTORY | QUERY | STP | CARD_OPS | query |
| UNBILLED_TRANSACTIONS | QUERY | STP | CARD_OPS | query |
| PENDING_AUTHORISATIONS | QUERY | STP | CARD_OPS | query |
| REWARDS_BALANCE | QUERY | STP | CARD_OPS | query |
| REWARDS_HISTORY | QUERY | STP | CARD_OPS | query |
| INTEREST_AND_APR_DETAILS | QUERY | STP | CARD_OPS | query |
| FEE_SCHEDULE | QUERY | STP | CARD_OPS | query |
| LOAN_FORECLOSURE_QUOTE | QUERY | STP | LOAN_OPS | query |
| CARD_LIST_AND_DETAILS | QUERY | STP | CARD_OPS | query |
| UPI_HANDLE_STATUS | QUERY | STP | CARD_OPS | query |
| LIMIT_UTILISATION_BREAKDOWN | QUERY | STP | CARD_OPS | query |
| REPAYMENT_HISTORY | QUERY | STP | CARD_OPS | query |
| COMMUNICATION_HISTORY | QUERY | STP | CARD_OPS | query |
| PROFILE_AND_KYC_DETAILS | QUERY | STP | CARD_OPS | query |
| PROGRAM_FEATURES_AND_BENEFITS | QUERY | STP | CARD_OPS | query |
| NEXT_STATEMENT_DATE | QUERY | STP | CARD_OPS | query |
| PRE_APPROVED_OFFERS | QUERY | STP | CARD_OPS | query |
| CALL_VERIFICATION | QUERY | STP | CARD_OPS | query |
| FEE_WAIVER_ELIGIBILITY | QUERY | STP | CARD_OPS | query |
| INTEREST_CHARGE_EXPLANATION | QUERY | STP | CARD_OPS | query |
| PROMISE_TO_PAY_STATUS | QUERY | STP | COLLECTIONS | query |
| SETTLEMENT_STATUS | QUERY | STP | COLLECTIONS | query |
| LIMIT_CHANGE_HISTORY | QUERY | STP | CARD_OPS | query |
| CONSENTS_ON_FILE | QUERY | STP | CARD_OPS | query |
| REWARDS_ADJUSTMENT | REQUEST | NSTP | CARD_OPS | credit |

`*` marks a code whose catalogue workflow is overridden at runtime by its program
SERVICE_REQUEST policy (`cms/services/sr_policy.py`). The policy can turn it into
auto-resolve (STP), approval by a named team (NSTP), or denial, depending on
amount slabs and eligibility checks. The seeded policies are in `cms/seed.py`.

---

## Which request codes are policy-evaluated
One rule per code, in `cms/services/voice_requests.py` (`policy_rule`), shared by the
agent tool and `POST /unhold/service-requests`.

| Rule | Codes |
|---|---|
| **Policy required** (no program policy means denied) | FEE_WAIVER, INTEREST_WAIVER, LIMIT_INCREASE, SUPPLEMENTARY_CARD, ADDON_CARD, ONE_TIME_SETTLEMENT |
| **Policy if configured** (a program policy decides; otherwise the catalogue workflow applies) | every other REQUEST code |
| **Never policy-evaluated** (catalogue workflow and team) | every COMPLAINT code |

## Tool layer and legacy mode
Every tool call passes one checkpoint (`agents/tools/registry.py`): allow-list,
account scope, verification, confirmation, exactly-once, timeouts, trace. The gates
that change agent behaviour (allow-list, verification, confirmation) apply in
**harness mode**. Today's `/chat` agents run in **legacy mode**, which keeps their
old behaviour; it ends for inbound in **W6** (with `CMS_REQUIRE_CALLER_VERIFICATION`)
and for outbound in **W10**. The eight agents in this folder are refused in legacy
mode.

## Changes to existing code that W1 implies

| Change | Where | Workstream |
|---|---|---|
| `agent_brief.INBOUND_BY_CATEGORY` / `agents_for` must name the new specialists, so each agent only gets its own policies | `cms/services/agent_brief.py` | W4 |
| Verification gate in the tool layer, verified state on `VoiceSession` | `agents/tools/`, `cms/models.py` | done (W2, W3) |
| New tools: `verify_caller`, `list_cards`, `handoff_to_human` | `agents/tools/` | done (W3) |
| `CHANNEL_LIMIT_TOGGLE` is labelled STP in the catalogue, but with `channel` / `enabled` params it stays OPEN until another user approves (maker-checker, tested in `test_channel_limits.py`). Left as is; see the card specialist's open questions | `cms/services/service_requests.py` | open (product) |
| `BUREAU_DISPUTE`, `SERVICE_QUALITY`, `CHANNEL_LIMIT_SET`, `CHANNEL_LIMIT_UPDATE` have no STP executor; they stay pending for a team | (by design) | — |
