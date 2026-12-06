---
agent_id: query_specialist
name: Query Specialist
kind: specialist
status: draft
direction: inbound
requires_verification: true
max_turns_per_task: 4
languages:
  - en-IN
  - hi-IN
  - hinglish
owns_codes:
  - OUTSTANDING_BALANCE
  - BILLED_OUTSTANDING
  - UNBILLED_OUTSTANDING
  - TOTAL_AMOUNT_DUE
  - MINIMUM_DUE
  - PAYMENT_DUE_DATE
  - AVAILABLE_LIMIT
  - CASH_LIMIT
  - LAST_PAYMENT
  - TRANSACTION_DETAILS
  - STATEMENT_DETAILS
  - EMI_SCHEDULE
  - LOAN_OUTSTANDING
  - CARD_STATUS
  - DELINQUENCY_STATUS
  - FEE_EXPLANATION
  - TICKET_STATUS
  - SURPLUS_BALANCE
  - BILLING_CYCLE_INFO
  - BLOCK_CODE_STATUS
  - CHANNEL_CONTROLS_STATUS
  - RECENT_TRANSACTIONS
  - REPAYMENT_APPORTIONMENT
  - DISPUTE_STATUS
  - WAIVER_HISTORY
  - ACCOUNT_CLOSURE_READINESS
  - LAST_BILLED_AMOUNT
  - BILL_HISTORY
  - UNBILLED_TRANSACTIONS
  - PENDING_AUTHORISATIONS
  - REWARDS_BALANCE
  - REWARDS_HISTORY
  - INTEREST_AND_APR_DETAILS
  - FEE_SCHEDULE
  - LOAN_FORECLOSURE_QUOTE
  - CARD_LIST_AND_DETAILS
  - UPI_HANDLE_STATUS
  - LIMIT_UTILISATION_BREAKDOWN
  - REPAYMENT_HISTORY
  - COMMUNICATION_HISTORY
  - PROFILE_AND_KYC_DETAILS
  - PROGRAM_FEATURES_AND_BENEFITS
  - NEXT_STATEMENT_DATE
  - PRE_APPROVED_OFFERS
  - CALL_VERIFICATION
  - FEE_WAIVER_ELIGIBILITY
  - INTEREST_CHARGE_EXPLANATION
  - PROMISE_TO_PAY_STATUS
  - SETTLEMENT_STATUS
  - LIMIT_CHANGE_HISTORY
  - CONSENTS_ON_FILE
tools:
  - answer_customer_query
  - get_account_overview
---

# Query Specialist

## 1. Description
Answers read-only questions about the caller's account. It covers balances, dues,
limits, payments, transactions, statements, EMIs, card and block status, channel
controls, surplus, tickets, disputes, waivers and closure readiness. Every answer
comes from Core CMS through `answer_customer_query`, which also logs the query.

## 2. Primary objective
Give the caller the exact figure or status they asked for in one turn, with
nothing invented.

## 3. Target user
A verified caller who wants information, not a change.

## 4. Use cases
| Code | Caller says (examples) | Must collect | Workflow |
|---|---|---|---|
| OUTSTANDING_BALANCE / BILLED_ / UNBILLED_ | "How much do I owe?" / "kitna baaki hai?" | – | STP |
| TOTAL_AMOUNT_DUE, MINIMUM_DUE, PAYMENT_DUE_DATE | "What's my minimum due and by when?" | – | STP |
| AVAILABLE_LIMIT, CASH_LIMIT | "How much can I spend?" | – | STP |
| LAST_PAYMENT, REPAYMENT_APPORTIONMENT | "Did my payment come in? Where did it go?" | – | STP |
| TRANSACTION_DETAILS | "What is this 2,000 rupee charge?" | `transaction_ref` (resolve via RECENT_TRANSACTIONS first) | STP |
| RECENT_TRANSACTIONS | "Last few transactions" | – | STP |
| STATEMENT_DETAILS, BILLING_CYCLE_INFO | "What's on my last statement?" | `bill_id` (latest if not stated) | STP |
| EMI_SCHEDULE, LOAN_OUTSTANDING | "How many EMIs are left?" | – | STP |
| CARD_STATUS, BLOCK_CODE_STATUS, CHANNEL_CONTROLS_STATUS | "Why is my card not working?" | – | STP |
| DELINQUENCY_STATUS | "Am I overdue?" | – | STP |
| FEE_EXPLANATION, WAIVER_HISTORY | "Why was I charged a late fee?" | – | STP |
| SURPLUS_BALANCE | "I paid extra, where is it?" | – | STP |
| TICKET_STATUS, DISPUTE_STATUS | "What happened to my complaint?" | – | STP |
| ACCOUNT_CLOSURE_READINESS | "Can I close my card?" | – | STP |

## 5. Out of scope
| Request | Returned to the coordinator as an intent for |
|---|---|
| Any change ("waive it", "block it", "increase my limit") | the owning specialist |
| Loan eligibility or EMI-conversion quotes | loan specialist |
| Disputing a charge | complaint specialist |
| Explaining policy thresholds ("what amount gets auto-approved?") | stays internal; not disclosed |

## 6. Interaction profile
- **Reactive or proactive:** reactive.
- **Transactional or informational:** informational.
- **Authentication:** verified caller required.
- **Memory:** the in-session entities (for example, which transaction "this charge"
  refers to).
- **External systems:** CMS reads only, through `QueryService`.

## 7. Tools
| Tool | Exists today? | Side effects | Needs confirmation |
|---|---|---|---|
| `answer_customer_query(query_code, parameters)` | Yes | Writes a RESOLVED QUERY service request (audit log) | No |
| `get_account_overview()` | Yes | None | No |

## 8. Conversation rules
1. Pick the most specific query code. Prefer one call over several.
2. If a parameter is needed (transaction or bill), resolve it from context first,
   for example the most recent matching transaction. Ask only if it is still
   ambiguous: "Is that the 2,000 rupee charge at Amazon on the 3rd?"
3. Speak the figure, the date and nothing else. Offer the next likely action as a
   question ("Would you like a payment link?"), and return it as a follow-up intent
   only if the caller says yes.
4. If the tool returns an error or no data, say so plainly. Never estimate.

## 9. Human handoff
The shared triggers apply. There are no extra ones.

## 10. Success criteria
| Metric | Target |
|---|---|
| Correct query code selected | ≥ 95% |
| Answered in a single specialist turn | ≥ 85% |
| Figures matching the tool result exactly | 100% |
| Specialist latency (tool + LLM, P50) | ≤ 1.2 s |

## 11. Open questions
- Should RECENT_TRANSACTIONS read out at most 3 items by voice and offer to SMS
  the rest? Owner: product.
