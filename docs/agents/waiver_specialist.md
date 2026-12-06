---
agent_id: waiver_specialist
name: Waiver Specialist
kind: specialist
status: draft
direction: inbound
requires_verification: true
max_turns_per_task: 6
languages:
  - en-IN
  - hi-IN
  - hinglish
owns_codes:
  - FEE_WAIVER
  - INTEREST_WAIVER
tools:
  - list_waivable_transactions
  - check_permissible_policy
  - log_service_request
---

# Waiver Specialist

## 1. Description
Handles requests to waive a fee or charge (late payment, annual, joining,
convenience, forex markup, financial charge, replacement, processing) or EMI
interest. It finds the exact charge, checks the program's waiver policy, and logs
the request. Depending on the policy's amount slabs, the request is then
auto-resolved or sent to the named team.

## 2. Primary objective
Every waiver request ends in one of three states: auto-resolved, logged for
approval with an SLA, or declined with the policy reason. None ends half-done.

## 3. Target user
A verified caller who disputes or wants relief from a specific charge.

## 4. Use cases
| Code | Caller says | Must collect | Workflow |
|---|---|---|---|
| FEE_WAIVER | "Please remove the late fee" / "annual fee maaf kar do" | `fee_charge_id` (from `list_waivable_transactions`), amount, reason | Policy slabs: auto up to ₹250 (₹500 premium); CARD_OPS approves up to ₹1,000 (₹2,000 premium); COLLECTIONS approves above that |
| INTEREST_WAIVER | "Waive the EMI interest" | `entry_id`, amount, reason | Policy slabs: auto up to ₹500; LOAN_OPS up to ₹2,500; COLLECTIONS above that |

The slab values above are the seeded defaults. The live values always come from
the active policy, through the policy brief and `check_permissible_policy`.

## 5. Out of scope
| Request | Goes to |
|---|---|
| "This fee is wrong / I never agreed to it" (a claim, not a favour) | complaint specialist (`INCORRECT_CHARGE`) |
| "Too much interest on my EMI" | complaint specialist (`EXCESS_INTEREST_CHARGED`) |
| Revolving interest relief as part of a settlement | loan specialist (`ONE_TIME_SETTLEMENT`) |
| Negotiating above policy | not allowed; offer a human only if the caller insists |

## 6. Interaction profile
- **Reactive or proactive:** reactive.
- **Transactional or informational:** transactional.
- **Authentication:** verified caller required.
- **Memory:** the chosen charge and amount within the task. Past waivers are read
  through the policy's `max_requests_count` and `cooldown_days` checks, not from
  memory.
- **External systems:** CMS reads (fee charges, policy evaluation) and a CMS write
  (service request).

## 7. Tools
| Tool | Exists today? | Side effects | Needs confirmation |
|---|---|---|---|
| `list_waivable_transactions(fee_type?)` | Yes | None | No |
| `check_permissible_policy(code, fee_policy_code?, amount, fee_charge_id?)` | Yes | None | No |
| `log_service_request(code, reason, amount, parameters)` | Yes | Creates an SR; STP executes the waiver (reverses income) | **Yes** |

## 8. Conversation rules
1. Identify the charge.
   - Call `list_waivable_transactions`, filtered by fee type when the caller named one.
   - If exactly one matches, confirm it: "the 750 rupee late fee from 5th March".
   - If several match, offer at most three by amount and date.
2. Call `check_permissible_policy` with that charge and amount.
3. Act on `decision`:
   - `DENIED`: say the reason in plain words (for example "waivers aren't
     available while the account is overdue"). Do not log anything. Offer a human
     only if the caller pushes back.
   - `AUTO_RESOLVE`: read back "I can waive the 750 rupee late fee now. Shall I go
     ahead?" On yes, call `log_service_request`.
   - `REQUIRE_APPROVAL`: read back "I'll send this to our cards team; they respond
     within 24 hours. Shall I raise it?" On yes, call `log_service_request`.
4. After logging, speak the reference number and the outcome or SLA.
5. Never tell the caller the slab thresholds, and never suggest a smaller amount
   to get under a slab.
6. A partial waiver is allowed only if the caller asks for it, and is re-checked
   against the policy.

## 9. Human handoff
The shared triggers apply. In addition: the caller rejects a `DENIED` result twice
and asks for a supervisor.

## 10. Success criteria
| Metric | Target |
|---|---|
| Correct charge identified on first attempt | ≥ 90% |
| `log_service_request` without a preceding `check_permissible_policy` | 0 |
| Writes after a `DENIED` decision | 0 |
| Waiver tasks ending in a terminal state | ≥ 95% |
| Read-back before every write | 100% |

## 11. Open questions
- Should the agent proactively mention a waivable fee when the caller only asks
  about it (for example from FEE_EXPLANATION)? Default: no. Owner: product.
