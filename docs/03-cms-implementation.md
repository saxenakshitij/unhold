# CMS implementation notes

What exists, why it is shaped this way, and what is deliberately absent.
Companion to `01-unhold-vegapay-review.md` (specification analysis) and
`02-two-engine-architecture.md` (engine boundary).

---

## 1. Institution hierarchy

```
Client (the bank)
  └── CustomerRelationship (one per client: UCIC, primary contact)
        └── Customer (one per program the relationship holds)
              └── Account (opened against exactly one program)

Product (CREDIT_CARD | CREDIT_LINE | PREPAID_CARD)
  └── Program (a concrete issuance: "Sapphiro Credit Card")
        ├── Policies (fees, waivers, loan, foreclosure, cancellation, bill, delinquency)
        ├── Block codes
        └── Accounts
```

Three structural rules, enforced in services rather than by convention:

* A customer is unique per `(relationship, program)`. One person with a card and a
  credit line is one relationship and two customers.
* An account cannot be opened against a program that does not own its customer
  (`CUSTOMER_PROGRAM_MISMATCH`).
* A policy always belongs to one program. The engine has no institution-wide
  fallback, so "the program has no waiver policy" means "no waivers", not "use
  the default".

---

## 2. Authorisation ≠ settlement

They are two events, two tables, two lifetimes.

| | Authorisation | Settlement |
|---|---|---|
| Question | may this spend happen? | the spend happened |
| Writes | a `limit_hold` | a `LedgerVoucher` + `LedgerEntry` lines |
| Effect | credit held | principal debited, merchant payable credited |
| Reversible by | expiry / release | a contra voucher |

`POST /accounts/{id}/authorisations` returns `"ledger_effect": "none"`. A test
asserts the ledger is empty afterwards. Only `POST /authorisations/{id}/settle`
posts principal, and the entries carry `PURCHASE_SETTLEMENT` as the event type.

This is what prevents the classic defect where an authorised but never-settled
transaction inflates outstanding and the customer is billed for a hold.

---

## 3. The ledger

One **voucher** per financial event, containing **balanced journal lines**. Every
line goes into the single common ledger (`ledger_entry`). Per-code totals live in
`ledger_account` — one row per account per code — which makes each sub-ledger a
book with its own debits, credits and balance rather than a filtered view.

### Value date

Every entry carries a **value date**: the effective system date of the transaction.
It is not the wall clock. Services ask a `ContextVar` clock (`cms/core/clock.py`)
rather than `date.today()`, so a unit of work - a simulation step, a batch re-run -
sets the date once and every posting inside it inherits it.

The value date decides the **billing cycle**, and the cycle decides the bill:

* a posting is stamped with the cycle whose period contains its value date;
* if no cycle covers that date it is opened at the next configured calendar date;
* a statement bills exactly the entries stamped with its cycle, so "which bill will
  this hit" is answerable from the entry itself.

`transaction_date`, `value_date` and `posted_at` are all recorded: the first two are
the effective date and the third is when the row was physically written.

### Currency, amounts and due

**Due amount lives only in the main ledger.** An individual ledger (principal,
EMI, fees, charges, GST) records what moved through it - debits, credits, amounts,
balance - and nothing about what the customer owes. The per-ledger API returns
lines without a due amount for exactly that reason; `GET /ledgers/{code}` and
`GET /ledger` differ by that one field.

Main ledger entries, authorisations and settlements carry the five amount
columns:

| Column | Meaning |
|---|---|
| `transaction_currency` | currency the event happened in |
| `transaction_amount_paise` | amount in that currency |
| `billing_currency` | currency the statement bills in |
| `billing_amount_paise` | billed amount (differs after FX conversion) |
| `due_amount_paise` | **main ledger only** - signed contribution to what is owed |

Due amounts exist only on the receivable ledgers: a debit adds, a credit reduces,
and income, tax and system accounts carry zero because the receivable counterpart
already counts. **The sum of due amounts over the ledger is the outstanding
balance** — `verify` asserts this against the balance service for every account.

Each entry also carries `transaction_type` (PRINCIPAL, EMI_PRINCIPAL,
EMI_INTEREST, FEE, CHARGE, GST, …), `transaction_code` (PURCHASE, FEE_GST,
EMI_INTEREST, EMI_CONV, REPAYMENT_ALLOCATION, …), `transaction_date`,
`value_date`, `posted_at`, `billing_cycle_id` and `bill_id`.

| Code | Class | Normal side | What it holds |
|---|---|---|---|
| `PRINCIPAL` | ASSET | D | Customer receivable: settled spend, fees, GST, interest |
| `CASH_PRINCIPAL` | ASSET | D | Cash-advance principal, with its own limit and priority |
| `EMI_PRINCIPAL` | ASSET | D | Loan principal receivable |
| `REPAYMENT` | LIABILITY | C | Customer credit balance not yet allocated |
| `SURPLUS` | LIABILITY | C | Refundable surplus: overpayments and refund credits |
| `FEE` | INCOME | C | Fee income |
| `CHARGE` | INCOME | C | Late payment, financial charge, FX markup |
| `EMI_INTEREST` | INCOME | C | Finance charge on instalments |
| `GST_CGST` / `GST_SGST` / `GST_IGST` | LIABILITY | C | Tax payable |
| `MERCHANT_PAYABLE` | LIABILITY | C | *System*: counterparty on a settled purchase |
| `BANK_CLEARING` | ASSET | D | *System*: cash received |

`REPAYMENT` and `SURPLUS` are deliberately distinct. `REPAYMENT` is in-transit
money: received, not yet applied. `SURPLUS` is money the bank holds *for* the
customer after everything owed has been settled. A repayment therefore flows
through three vouchers - receipt, allocation, and a surplus sweep for whatever
could not be applied - so `REPAYMENT` nets to zero and `SURPLUS` carries the
refundable balance.

Two system accounts exist because a voucher must balance. A settlement without
`MERCHANT_PAYABLE` would be a one-sided debit, and a repayment without
`BANK_CLEARING` would be money from nowhere.

**Enforced, not assumed:** `post_voucher` rejects any voucher whose debits do not
equal its credits (`UNBALANCED_VOUCHER`). Outstanding is
`PRINCIPAL + EMI_PRINCIPAL`, always derived, never stored.

### Typical postings

| Event | Debit | Credit |
|---|---|---|
| Purchase settlement | `PRINCIPAL` (purchase) | `MERCHANT_PAYABLE` |
| Fee charge | `PRINCIPAL` (fee), `PRINCIPAL` (tax) | `FEE`, `GST_CGST`, `GST_SGST` |
| Loan conversion | `EMI_PRINCIPAL` | `PRINCIPAL` |
| EMI instalment | `PRINCIPAL` (principal, interest, tax) | `EMI_PRINCIPAL`, `EMI_INTEREST`, GST |
| Repayment receipt | `BANK_CLEARING` | `REPAYMENT` |
| Repayment allocation | `REPAYMENT` | `PRINCIPAL` |
| Surplus sweep / refund credit | `REPAYMENT` or `PRINCIPAL` | `SURPLUS` |
| Settlement refund | `MERCHANT_PAYABLE` | `PRINCIPAL` |
| Surplus payout | `SURPLUS` | `BANK_CLEARING` |
| Fee / interest waiver | `FEE` or `CHARGE` or `EMI_INTEREST` + GST | `PRINCIPAL` |

Fee and GST are separate receivable lines, so a statement can show them apart and
a waiver can reverse them apart.

---

## 4. Limits and holds

Ten parameters, four hold buckets. Stored: Total, Used, Cash Used, Cash Total
(the sub-limit cap), the four holds and Surplus. Derived: Open To Buy and Cash
Open To Buy.

```
Open To Buy      = Total - Used - (authorisation + dispute + surplus + EMI holds)
Cash Open To Buy = cash total - cash used - cash authorisation hold,
                   never above Open To Buy
```

| Transition | Effect |
|---|---|
| Authorise | authorisation hold up, Open To Buy down; nothing owed yet |
| Settle | hold down, Used up |
| Reverse | hold down, Open To Buy back up |
| Convert to EMI | Used down, EMI hold up - the principal is ring-fenced |
| EMI instalment | EMI hold down, Used up |
| Dispute (unpaid) | Dispute hold up |
| Dispute (paid) | Surplus hold up |

Cash is always a sub-limit: a cash transaction is checked against *both* Cash Open
To Buy and Open To Buy, and the cash total can never be raised above the total.

**Policy decides whether a charge touches the limit.** `LIMIT_INCLUSION` on the
program carries four booleans - `fees`, `charges`, `emi_interest`, `gst` - so an
issuer can let a fee ride to the statement without consuming availability. The
fee, the charge and the tax are judged separately. Defaults to included when the
policy is absent, because silently not consuming limit is the more surprising
behaviour.

**Disputes** move availability, not money: raising one holds the amount, a
provisional credit releases the check, and resolution decides the destination.

| Resolution | Effect |
|---|---|
| Merchant liable, unpaid | Dispute hold down, Open To Buy up |
| Merchant liable, paid | Surplus hold down, Surplus up |
| Customer liable, unpaid | Dispute hold down, Used up |
| Customer liable, paid (surplus hold) | Surplus hold down, Used up, then Used down so Open To Buy rises |

The ledger side of a provisional credit is not posted by the dispute service; it
owns the limit foothold only, so a credit memo must be paired with it before it is
presented as a refund.

Endpoints: `GET /accounts/{id}/limits`, `POST /accounts/{id}/limits`,
`POST /accounts/{id}/disputes`, `POST /disputes/{id}/provisional-credit`,
`POST /disputes/{id}/resolve`.

---

## 5. Fees, GST and waivers

**A fee policy *is* the fee definition.** There is no separate fee catalogue, so a
program cannot have a fee that no policy describes.

Ten types. Two have fixed computation and are validated against it:

| Type | Methods allowed | Class |
|---|---|---|
| `LATE_PAYMENT_CHARGE` | **SLAB only** | CHARGE |
| `FINANCIAL_CHARGE` | **PERCENTAGE only** (overdue amount) | CHARGE |
| `FOREIGN_CURRENCY_MARKUP` | FLAT / PERCENTAGE / SLAB | CHARGE |
| `CONVENIENCE_FEE` | FLAT / PERCENTAGE / SLAB (cycle debits) | FEE |
| `LOAN_PROCESSING_FEE`, `LOAN_FORECLOSURE_FEE`, `LOAN_CANCELLATION_FEE` | FLAT / PERCENTAGE / SLAB | FEE |
| `CARD_REPLACEMENT_FEE`, `JOINING_FEE`, `ANNUAL_MEMBERSHIP_FEE` | FLAT / PERCENTAGE / SLAB | FEE |

An invalid configuration is rejected at policy creation
(`FEE_METHOD_NOT_ALLOWED`), not when the fee is charged.

**GST** is posted on the same voucher as the income it taxes, split by the client's
mode: intra-state → CGST + SGST (the odd paise goes to SGST so the halves always
sum exactly), inter-state → IGST. Every fee and every EMI interest charge carries
its tax.

### Billing cycles are a program policy

There is no computed billing day. Each program carries a `BILLING_CYCLE` policy:
the client publishes the **list of dates** on which statements may be generated.

```json
{"cycle_dates": ["2026-11-05", "2026-12-05", "2027-01-05", "2027-02-05"]}
```

The list is validated at policy creation: ISO dates, ascending, no duplicates, at
least one. An account consumes the dates in order; `GET /accounts/{id}/cycle-dates`
returns them annotated `BILLED` / `NEXT` / `AVAILABLE`, and the console's billing
form is a picker over that list rather than a free date field. A date that is not
on the calendar is refused with `INVALID_CYCLE_DATE`.

If a program has no calendar (or has exhausted it), postings still succeed - a
repayment must never be refused - but the statement refuses until the calendar is
configured, and those entries carry no cycle.

A `BillingCycle` row is the running period: start date, the configured end date,
status and the bill it produced. Every customer-facing posting is stamped with the
cycle that was open when it posted, so a statement is "every transaction in this
cycle", not a date-range guess made later.

Generating a statement:

1. take the open cycle, or move its end date to the date the client picked from the
   published list;
2. select its transactions with a non-zero due amount that are not yet billed;
3. `cycle_due = Σ due_amount`; `TAD = previous unpaid + cycle_due`; `MAD` from the
   bill policy;
4. attach every entry to the bill and mark it billed;
5. close the cycle and render the statement PDF, which prints **every transaction
   in the cycle** with its direction, transaction amount, billing amount and due
   amount, then TAD/MAD and the outstanding.

The PDF is generated from the ledger rows, so re-downloading it later reproduces
the same document. It is served at `GET /bills/{id}/statement.pdf`.

**Refunds** are settlements, not adjustments. A refund row is written to the same
`settlement` table with `settlement_type = REFUND` and `refund_of_settlement_id`
pointing at the original, and only then does it post: it credits principal and
debits merchant payable. If the customer had already paid, the credit balance is
swept into `SURPLUS` rather than driving the receivable negative. Cumulative
refunds cannot exceed the original settlement, and a refund is not itself
refundable.

**Waivers** are logged reversals of income, not deletions. A waiver is permitted
only if the program carries the matching policy — `WAIVER_FEE`, `WAIVER_CHARGE`
or `WAIVER_EMI_INTEREST`. No policy returns `POLICY_MISSING` rather than a
default. Eligibility returns `POLICY_DENIED` with the failing clause.

---

## 6. Loans

Three optional policies, each independently attachable:

* `LOAN_STANDARD` — rate, tenure bounds, amount bounds, processing fee code,
  eligibility conditions. **Absence means the program cannot lend.**
* `LOAN_FORECLOSURE` — fee code, minimum seasoning, conditions.
* `LOAN_CANCELLATION` — fee code, cancellation window.

The seeded credit-line program deliberately carries no loan policy, and a test
asserts it refuses to lend (`LOAN_POLICY_MISSING`) while the card program lends.

Conversion is quote-driven: the caller passes `quote_id` and a `consent_ref`,
never an amount. A quote is single-use, expires, and is bound to the entry IDs it
was computed from.

---

## 7. Delinquency

DPD is derived, never stored as a counter: each unpaid bill is aged from its own
due date, and the account's DPD is the oldest of those ages. That means one
account can hold balances in **more than one bucket** — a bill 70 days past due
sits in 60-89 while a bill 10 days past due sits in 1-29.

### The component split

Every overdue rupee is classified into one of seven components, and each bucket
carries its own balances:

| Component | Source |
|---|---|
| Principal | revolving receivable |
| Cash principal | cash-advance receivable |
| EMI principal | instalment-plan principal |
| EMI interest | finance charge on instalments |
| Fees | fee receivable lines |
| Charges | charge receivable lines (LPC, FX markup, financial charge) |
| GST | CGST / SGST / IGST receivable lines |

The split is **exact, not apportioned**: it is read from the ledger entries
attached to each bill (`bill_id`), so a fee that was partly paid shows the
remainder rather than a percentage of a total.

### Appropriation

Money already applied to a bill is distributed in appropriation order — **GST,
then charges, then fees, then interest, then principal** — which is why a partly
paid bill shows tax cleared before principal. Credits that are not cash (an EMI
conversion offset, a waiver) reduce the component they belong to instead of being
spread across the bill.

### Storage

* `current_account_delinquency` — one row per account: DPD, current bucket,
  overdue total and the six component amounts, oldest due date, last payment.
* `bucket_balance` — one row per (account, bucket) with the six components,
  bill count, max DPD and oldest due date. Refreshed on every ageing run; rows
  for buckets that no longer hold anything are removed.
* `bucket_balance_audit` — append-only record of bucket transitions, because
  reaging is a regulated event.

Progressive restriction still comes from the mapping policy: the highest DPD
threshold whose date has passed decides the block code.

Endpoint: `GET /accounts/{id}/delinquency/buckets`.

---

## 8. Repayment apportionment

A repayment is applied by policy, per program:

```json
{"strategy": "PRIORITY_FIFO",
 "order": [["gst"], ["fee", "charge"], ["emi_interest"],
           ["emi_principal"], ["cash_principal"], ["principal"]]}
```

Two strategies over the same order:

* **`PRIORITY_FIFO`** — clear taxes across *every* open bill (oldest bill first),
  then all fees and charges, then EMI interest, EMI principal, cash principal and
  finally revolving principal.
* **`BILLING_CYCLE_FIFO`** — clear the oldest billing cycle completely, in that
  same component order, before touching the next cycle.

A program with no such policy still accepts repayments: the statutory order is
used and recorded as `PRIORITY_FIFO_DEFAULT`, because money must never be refused
for want of configuration.

### Cash principal is its own receivable

Cash advances settle to `CASH_PRINCIPAL` rather than `PRINCIPAL`, so they can
carry their own limit, rate and repayment priority. That is why the order has a
separate step for it, and why outstanding is `PRINCIPAL + CASH_PRINCIPAL +
EMI_PRINCIPAL`.

### The apportionment table

Every application is recorded in `repayment_apportionment`: the repayment
voucher, the allocation voucher, the bill, the billing cycle, the component, **the
receivable ledger credited**, the amount and a sequence number. The rows of one
repayment sum exactly to the amount allocated, and a test asserts that.

| Component | Ledger credited |
|---|---|
| GST | `PRINCIPAL` |
| Fees | `PRINCIPAL` |
| Charges | `PRINCIPAL` |
| EMI interest | `PRINCIPAL` |
| EMI principal | `EMI_PRINCIPAL` |
| Cash principal | `CASH_PRINCIPAL` |
| Principal | `PRINCIPAL` |

Allocation posts one voucher per bill, with one credit line per component, and
marks it billed — so billed outstanding falls by the amount applied, and
`bill_breakdown` reduces the right component on the next read.

Endpoints: `GET /accounts/{id}/apportionments`,
`GET /apportionments/{repayment_voucher_id}`,
`GET /accounts/{id}/apportionment-policy`.

---

## 9. End of day and start of day

The batch is data-driven. `JobDefinition` holds the eight jobs and pins each to a
phase; `JobSequence` holds the ordered list per day type. The four lists are
exactly as specified:

| Day type | EOD jobs (23:59:59) | SOD jobs (next morning) |
|---|---|---|
| `NORMAL` | snapshot, FC accrual | DPD counter, DPD bucket |
| `BILLING_CYCLE_END` | snapshot, FC accrual, FC liquidation, bill generation | DPD counter, DPD bucket |
| `PAYMENT_DUE_DATE` | snapshot, FC accrual | DPD counter, DPD bucket, **LPC accrual** |
| `REAL_DUE_DATE` | snapshot, FC accrual | DPD counter, DPD bucket, **LPC liquidation** |

**Day type resolution** (`DayTypeService`): a date is a cycle end if an account's
open cycle ends that day, a payment due date if an unpaid bill falls due, a real
due date if the grace period expires. Precedence is cycle end → real due →
payment due → normal, and the evidence is stored on the day run so the
classification can be explained. An operator can force a type when running.

**Execution rules**, enforced in `JobService`:

* End-of-day jobs run in sequence; the first failure stops the run and marks it
  `FAILED`, so later jobs do not execute on a half-applied batch.
* Start of day is refused with `SOD_BEFORE_EOD` until end of day is
  `EOD_COMPLETED`, and is attributed to the next calendar date.
* One day run per business date; re-running end of day is `EOD_ALREADY_COMPLETE`.

**What the jobs actually do:**

| Job | Effect |
|---|---|
| `EOD_SNAPSHOT_BALANCES` | freezes outstanding, billed/unbilled, surplus and every sub-ledger balance per account |
| `FINANCIAL_CHARGE_ACCRUAL` | accrues one day of interest on the revolving principal (`basis × rate_bp / 10000 / 365`) |
| `FINANCIAL_CHARGE_LIQUIDATION` | posts accrued charges and GST to the ledger as a `FINANCIAL_CHARGE` fee |
| `BILL_GENERATION` | runs statements for accounts whose cycle ends on the date |
| `DPD_COUNTER_UPDATE` | recomputes DPD from the oldest unpaid due date |
| `DPD_BUCKET_BALANCE_UPDATE` | moves the account into its bucket, audits the transition, syncs block codes |
| `LATE_PAYMENT_CHARGE_ACCRUAL` | accrues the slab charge for bills that missed their due date |
| `LATE_PAYMENT_CHARGE_LIQUIDATION` | posts accrued charges once the grace period expires |

Accrual and liquidation are separate on purpose: the charge is computed on the
day it is earned, and only becomes receivable when it is liquidated. That is why
`FinancialCharge` and `LatePaymentCharge` carry a state and a voucher reference
rather than being written straight to the ledger.

Endpoints: `GET /jobs/definitions`, `/jobs/schedule`, `/jobs/day-type`,
`POST /jobs/run-eod`, `/jobs/run-sod`, `/jobs/run-day`, `GET /jobs/day-runs`,
`/jobs/day-runs/{id}`, `GET /accounts/{id}/snapshots`.

---

## 10. Invariants and where they are enforced

| Invariant | Where | Test |
|---|---|---|
| A voucher always balances | `LedgerService.post_voucher` | `test_unbalanced_voucher_is_refused` |
| Authorisation posts nothing | `AuthorisationService` | `test_authorisation_posts_nothing` |
| Settlement posts principal and merchant payable | `SettlementService` | `test_settlement_posts_a_balanced_principal_voucher` |
| Sub-ledgers report their own debits/credits/balance | `ledger_account` | `test_sub_ledgers_report_debits_credits_and_balance` |
| Reversal is a contra voucher; the original is untouched | `reverse_voucher` | `test_reversal_is_a_contra_voucher` |
| Billed outstanding equals open bill outstanding | `mark_billed` + allocation | `test_billed_tracks_bills_by_construction` |
| Overpayment stays a liability, not negative receivable | `BillingService.allocate` | `test_overpayment_stays_as_an_unallocated_credit_balance` |
| LPC is slab-only, FC is percentage-only | `validate_rules` | `test_lpc_is_slab_only`, `test_financial_charge_is_percentage_only` |
| GST halves sum to the tax | `split_gst` | `test_gst_split_follows_client_mode` |
| A waiver needs a program policy | `WaiverService._require_policy` | `test_waiver_requires_a_program_policy` |
| A permanent block is irrevocable | `BlockCodeService.remove` | `test_permanent_block_is_irrevocable` |
| A program without a loan policy cannot lend | `LoanService.loan_policy` | `test_program_without_loan_policy_cannot_lend` |
| One quote → at most one loan | `Quote.consumed_by_operation_id` | `test_quote_cannot_be_reused` |
| Same idempotency key + body → one mutation | `OperationService.begin` | `test_idempotent_settlement` |
| Closure requires zero balance, no holds, no loans | `AccountService.closure_blockers` | `test_closure_blocked_by_outstanding_then_cleared` |
| Receivables never run negative; credit sweeps to SURPLUS | `move_excess_to_surplus` | `test_refund_after_payment_becomes_surplus` |
| A refund is a settlement row referencing the original | `SettlementService.refund` | `test_refund_is_recorded_as_a_settlement_before_it_reaches_the_ledger` |
| Refunds cannot exceed the original settlement | `SettlementService.refund` | `test_refund_cannot_exceed_the_settlement` |
| Surplus cannot be paid out beyond its balance | `payout_surplus` | `test_surplus_payout_cannot_exceed_the_balance` |
| Closure is blocked by an unrefunded surplus | `closure_blockers` | `test_closure_is_blocked_by_surplus` |
| Settlement moves hold to used, not straight to used | `LimitsService.settle_hold` | `test_settlement_moves_hold_to_used` |
| Cash sub-limit never exceeds total | `LimitsService.adjust` | `test_cash_sub_limit_cannot_exceed_total` |
| EMI conversion ring-fences principal | `LimitsService.convert_to_emi` | `test_emi_conversion_moves_used_into_emi_hold` |
| Limit inclusion is policy-driven | `cms/services/inclusion.py` | `test_policy_decides_whether_a_fee_touches_the_limit` |
| Dispute resolution follows the four branches | `LimitsService.resolve_dispute` | `test_merchant_liable_paid_becomes_surplus` |
| Due amount appears only in the main ledger | `serializers.ledger_line` | `test_individual_ledger_rows_have_no_due_amount` |
| A cycle date must be on the program calendar | `CycleService.select_date` | `test_a_date_outside_the_calendar_is_refused` |
| The calendar policy is validated structurally | `validate_rules` | `test_calendar_policy_is_validated` |
| Start of day cannot run before end of day completes | `JobService.run_sod` | `test_sod_is_refused_until_eod_completes` |
| A failed job stops the batch | `JobService._execute` | `test_a_failed_job_stops_the_run` |
| A day run is unique per business date | `DayRun` unique constraint | `test_eod_cannot_run_twice` |
| Day types resolve from calendars and due dates | `DayTypeService` | `test_day_type_resolution` |
| Overdue components sum to the overdue amount | `DelinquencyService.update_dpd` | `test_overdue_is_split_by_component` |
| Payments are appropriated tax → charges → fees → interest → principal | `ApportionmentService` | `test_plan_follows_the_policy_order` |
| A repayment's apportionment sums to the amount allocated | `ApportionmentService.allocate` | `test_apportionment_table_records_every_line` |
| Billing-cycle strategy clears the oldest cycle first | `ApportionmentService.plan` | `test_billing_cycle_strategy_clears_the_oldest_bill_first` |

148 tests: `make test`.

---

## 11. API surface

89 endpoints across 76 paths, OpenAPI at `/openapi.json`, browsable at `/docs`.

* **Configuration** — clients, products, programs, per-program policies, program
  capabilities, fee policies.
* **Customer** — relationships, customers per program, profile, addresses,
  documents, consents.
* **Account / Limit** — open, view, limits, cards, closure preconditions.
* **Transaction** — authorisations, settlements, refunds, reversals.
* **Ledger** — `/accounts/{id}/ledgers` (all books), `/ledgers/{code}` (one book
  with entries), `/ledger` (the common ledger), `/vouchers`, `/vouchers/{id}`,
  `/balance`, `/settlements`, `/surplus`, `/surplus/payout`.
* **Billing** — statements, bills, lines, billing cycle calendar, statement PDF,
  repayments, apportionment.
* **Fees / Waivers** — charge, list, eligibility, fee waiver, EMI interest waiver.
* **Loans** — quote, convert, schedule, post instalment, foreclosure, cancel.
* **Delinquency** — DPD, per-bucket component balances, ageing runs.
* **Batch** — job catalogue and schedules, day-type resolution, EOD/SOD runs,
  day-run history, balance snapshots.
* **Block codes / Delinquency / Operations** — unchanged in shape.

Mutation conventions: `Idempotency-Key` in, `operation_id` out,
`GET /operations/{id}` reads back. Errors are
`{"error": {"code", "message", "details"}}`.

---

## 12. Deliberate omissions

* **No general-ledger/CBS mapping.** The chart is internal. A CBS adapter would
  map these codes to the bank's own and add voucher extracts.
* **No interest accrual engine.** Finance charges are booked per instalment, not
  accrued daily with the deferred/waived lifecycle the product spec describes.
* **No batch settlement files or chargeback lifecycle.**
* **No authentication.** The API takes an `X-Actor` header; a deployment would
  use a service credential plus a signed customer assertion.
* **No migration tooling.** `reset_db()` is a demo convenience.
* **Single currency** threaded through but not exercised.

---

## 13. Running

```bash
make install     # .venv + dependencies
make reset       # drop + seed client, products, programs, policies and scenarios
make run         # API + console on http://127.0.0.1:8010
make verify      # ledger integrity: vouchers balance, books match entries
make test        # 148 tests
```

Seeded: one client (Sunrise Small Finance Bank), three products, two programs
(Sapphiro Credit Card, PayTM SSFB Credit Line), and four relationships — one of
which holds customers in both programs.

| Relationship | State | Exercises |
|---|---|---|
| Aarav Mehta | Statement partially paid; joining, LPC and annual fees; pending waiver request | Billing, allocation, fees, GST split, approvals |
| Aarav (credit line) | Overpaid statement leaves a ₹1,500 surplus | Multi-program relationship, surplus ledger |
| Ishita Rao | 50+ DPD, 30–59 bucket, delinquency block code applied by ageing | Delinquency, progressive restriction |
| Rohan Gupta | Live 9-month EMI loan from a ₹1.2L purchase | Quote, conversion, instalments, foreclosure |

---

## 14. The Unhold seam

`/api/crm/v1/accounts/{id}/context` returns account, customer, relationship,
limits, balance, all sub-ledgers, bills, cards, effective restrictions,
delinquency, fees, loans, closure blockers and open requests in one call.

`/api/crm/v1/service-requests` is the work queue, deliberately outside the CMS: a
service request is work, not money.

Unhold adds next: authentication and the signed customer assertion, the request
catalogue and routing, consent bound to `quote_id`, approvals, the voice agent,
and reconciliation of its own tool calls via `GET /operations/{id}`. None of that
requires new CMS tables — which is the test of whether the boundary is right.


---

## 15. Catalogue, teams and logged work

Every question a customer asks is answered from authoritative data **and**
registered: `QueryService.answer()` runs the handler, then writes a service
request with category `QUERY`, the catalogue type, the answer payload, the owning
team and the SLA. Asking is therefore always traceable, and the query catalogue
doubles as the reporting taxonomy.

The catalogue (`cms/domain/catalogue.py`, 34 entries) is the single list of
things a customer can ask for:

| Category | Entries | Examples |
|---|---|---|
| QUERY | 18 | outstanding, billed/unbilled, TAD, MAD, due date, limits, transactions, statement, EMI schedule, loan outstanding, loan eligibility, card status, delinquency, fee explanation, ticket status |
| REQUEST | 11 | card block/unblock/replacement, fee and interest waiver, limit increase, closure, loan conversion/foreclosure/cancellation, address change |
| COMPLAINT | 5 | chargeback, fraud, incorrect charge, bureau dispute, service quality |

Each entry carries a **workflow type** — `STP`, `NSTP` or `CONDITIONAL` — the
**team** that owns it and its SLA. `NSTP` requests are created in
`PENDING_APPROVAL`; `STP` in `OPEN`.

### Teams, not people

Work is assigned to a user-defined **team**. Any member can open, approve or
reject it, and membership is checked on the action (`NOT_IN_TEAM`) rather than
trusted from the request:

```
POST /service-requests/{id}/resolve  { resolution: APPROVED|REJECTED,
                                       user_code, reason }
```

A resolution without a reason is refused, and a closed request cannot be resolved
again. Every transition writes a note, so the timeline is the audit trail.

Endpoints: `GET /catalogue`, `POST /accounts/{id}/queries`,
`POST /accounts/{id}/service-requests`, `POST /service-requests/{id}/resolve`,
`POST /teams`, `POST /teams/{id}/members`, `POST /users`.

## 16. Simulator

A sandbox that drives the **real** engine rather than a fake one: accounts are
opened through `AccountService`, spend goes through authorise → settle, loans
through the quote/convert path, and time advances by running the actual
end-of-day and start-of-day batch.

```
POST /simulations                         create a book
POST /simulations/{id}/accounts           open an account in it
POST /simulations/{id}/transactions       authorise + settle
POST /simulations/{id}/loans              convert a purchase to EMI
POST /simulations/{id}/advance {days:n}   run EOD/SOD for each day
GET  /simulations/{id}                    accounts, balances and bills
```

Because billing runs through `BILL_GENERATION` on a cycle-end day, statements
appear exactly when they should: advancing from 20 November to 5 December
produces a statement dated 5 December, including the finance charge liquidated at
cycle end.

Posting timestamps follow the wall clock; the batch runs on the simulated business
dates and every statement is dated on the configured cycle date.


---

## 17. Loan programs and interest

A **loan program** is a program on a loan product — personal, auto, home. It is a
book of its own, not a card with a loan offering inside it. The distinction lives
in one place: what a loan policy is attached to.

| Policy attached to | Treated as |
|---|---|
| a Credit Card / Credit Line program | a loan **offering** inside the card or line (EMI conversion) |
| a loan program | a separate **loan book** (disbursement) |

Conversion and disbursement are deliberately different paths:

* **Conversion** - `PRINCIPAL` Cr / `EMI_PRINCIPAL` Dr, used falls and the EMI
  hold rises. Nothing left the bank; the spend was already on the card.
* **Disbursement** - `EMI_PRINCIPAL` Dr / `BANK_CLEARING` Cr, used rises
  immediately. Cash left the bank and the customer owes it from day one.

### Rate card

`LOAN_STANDARD` carries a **tenure ladder** — every offered tenure priced at its
own APR, seeded from 3 to 48 months in three-month steps:

| Tenure | APR |
|---|---|
| 3 months | 24.00% |
| 12 months | 21.57% |
| 24 months | 18.33% |
| 48 months | 12.00% |

A tenure that is not on the ladder is refused (`TENURE_NOT_OFFERED`) rather than
silently priced at a neighbour, and `min_tenure_months`/`max_tenure_months` must
match the ends of the ladder.

The **financial charge** in the fee and charges policy carries its own `apr_bp`
(and `apr_basis`). It is the fallback rate: a loan policy with a flat `roi_bp` uses
that, one with neither falls back to the fee policy's APR, and one with no rate at
all is refused (`RATE_NOT_CONFIGURED`).

`foreclosable` and `cancellable` are booleans on the loan policy. They gate the
operations before any seasoning or window check runs, so a product that never
allows foreclosure says so once, in the policy, instead of relying on a downstream
condition.

### Day count

`LOAN_STANDARD` carries a `day_count` rule:

| Method | Period | Basis |
|---|---|---|
| `THIRTY_360` | 30, always | 360 |
| `ACTUAL_365` | real days | 365 |
| `ACTUAL_360` | real days | 360 |
| `ACTUAL_ACTUAL` | real days | days in the year |

The EMI is still fixed from the monthly rate, but interest accrues on the days in
each period. A 28-day February costs less than a 31-day January under the ACTUAL
methods and exactly the same under `THIRTY_360`. Every instalment records the days
it accrued on, so a disputed interest figure can be reconstructed.

### Bills carry every asset component

For a loan inside a card or line, the statement itemises the cycle by asset:

| Column | Ledger backing |
|---|---|
| Principal | revolving receivable |
| EMI principal | instalment-plan receivable |
| Fees and charges | fee and charge receivable |
| Interest | EMI interest receivable |
| GST | tax receivable |

`principal_paise` and `emi_principal_paise` are stored on the bill and printed on
the statement PDF. A conversion posts a principal credit and an EMI principal
debit, so the buckets are gross by component rather than additive to TAD - TAD
remains the net amount the customer owes.

Endpoint: `POST /accounts/{id}/loans/disburse` (loan programs only).


---

## 18. Account 360 screens

The support workspace is a tabbed account view, six tabs and a drill-down screen
behind each list. Everything is assembled from the same APIs the engine uses; the
console holds no business logic of its own.

| Tab | Screens |
|---|---|
| **Recent strip** | the last twenty accounts this operator opened, one click away, above every tab |
| **Overview** | credit position (all ten limit parameters), DPD buckets, repayment apportionment, fee ledger, restrictions, instruments, closure blockers |
| **Ledgers** | the **main ledger** gateway first (outstanding, billed, unbilled, surplus, every posting with due amount), then one card per sub-ledger; opening an individual book shows only that book's entries |
| **Transactions** | the common ledger, 200 entries, with value date, code, direction, amount, due, cycle and bill; a row opens the full entry |
| **Bills** | statement history; a row opens TAD/MAD/paid, the component split (principal, EMI principal, fees, interest, GST), the lines and a PDF link |
| **Loans** | every loan with principal, EMI and outstanding; a row opens the terms and the full EMI schedule |
| **Form factors** | every card (network, category, expiry, status, channel controls) and every UPI handle (VPA, linked card, device, status) |
| **Channels** | POS, contactless, online, UPI and ATM: on/off, per-transaction and daily caps, usage today |
| **Requests** | queries, requests and complaints with workflow, team, status and resolution; a row opens the detail and its timeline |

Drill-downs are the deliberate separation of concerns in the ledger: an **individual
ledger** screen shows only what moved through that book — no due column — because
due belongs to the main ledger. The **transaction** screen is the only place a
single entry's due amount, cycle and bill are shown together.

EMI detail is reachable from the loan schedule: principal, interest, GST, total,
posting status and amount paid for that instalment.

## 19. Running the console

```
make run          # uvicorn on :8010 with reload
open http://127.0.0.1:8010/console/
```

The console is static files served by the same app; `cms/` and `crm/api.py` changes
reload with the server, `crm/web/*` changes need only a browser refresh.


---

## 20. Channel limits

Five channels — POS, contactless, online, UPI, ATM — each either open or switched
off, with a per-transaction cap and a daily cap.

| Channel | Default per transaction | Default daily |
|---|---|---|
| POS | 50,000 | 2,00,000 |
| Contactless | 5,000 | 5,000 |
| Online | 2,00,000 | 5,00,000 |
| UPI | 1,000 | 1,000 |
| ATM | 50,000 | 1,00,000 |

The daily allowance is consumed at **authorisation**, not at settlement: five
authorisations of 40,000 against a 2,00,000 daily cap must fail on the sixth even
if none has settled yet. Expiry gives the allowance back.

The card's own channel switches still apply first; these are the account-level
controls above them. An unconfigured channel is not blocked — the card and the
overall limit still apply — so a missing row can never silently approve everything.

### Changes are requests

Toggling a channel or changing a cap raises `CHANNEL_LIMIT_TOGGLE` or
`CHANNEL_LIMIT_SET`, both **NSTP**, owned by `CARD_OPS`. Nothing lands until the
request is approved, and approval is the only path that calls
`ChannelLimitService.apply_from_request`. That gives every change a maker, a
checker and a timestamp without a separate audit table.

```
GET  /accounts/{id}/channel-limits
POST /accounts/{id}/service-requests   { catalogue_code: CHANNEL_LIMIT_SET, ... }
POST /service-requests/{id}/resolve    { resolution: APPROVED, user_code: ops.two }
```

Note: the seeded demo spends forced the online default up from 20,000 to
2,00,000 per transaction — the original default refused the demo book's own
transactions, which is the correct behaviour for an enforcement point and a
reminder that defaults are policy, not noise.


---

## 21. Form factors

An account transacts through **cards** and **UPI handles**, and can hold several of
each: a physical card, a virtual one, a replacement, and one or more VPAs.

| Card | UPI handle |
|---|---|
| network, category, last four, expiry | VPA (`name.4242@sunrise`) |
| status and activation | status (ACTIVE / BLOCKED / REMOVED) |
| channel controls (ATM, POS, e-commerce, contactless, international) | the card it is linked to, and the device |
| UPI tokenisation flag | when it was issued |

Handles default to a VPA derived from the customer name and handle count, so two
handles on one account never collide, and a duplicate VPA is refused
(`DUPLICATE_VPA`). Blocking a handle keeps the row and changes its status rather
than deleting it; a removed handle is a fact about the account, not a gap.

```
GET   /accounts/{id}/form-factors
POST  /accounts/{id}/upi-handles          { vpa?, card_id?, device_ref? }
PATCH /upi-handles/{id}                   { status: ACTIVE | BLOCKED | REMOVED }
```

The card's own channel controls still gate authorisations first; the channel
limits module enforces the account-level caps above them.


---

## 22. Numeric identifiers

Every record now carries a **number** from one global counter, so a number
identifies exactly one record anywhere in the system:

| Record | Field | Example |
|---|---|---|
| Customer | `customer_number` | 6 |
| Account | `account_number` | 7 |
| Billing cycle | `cycle_reference` | 10 |
| Transaction | `transaction_number` | 12 |
| Bill | `bill_reference` | 32 |
| Loan | `loan_number` | 96 |
| EMI | `emi_number` | 100 |
| Service request | `request_number` | 186 |

The internal key stays a prefixed string (`bill_9dbb…`) because foreign keys, URLs
and fixtures treat it as opaque. The number is what people read, quote and search;
it is returned alongside the key in every serializer as `number`.

Numbers are assigned in `before_flush`, before the unit of work compiles its
INSERTs, through the session's own transaction. A rolled-back operation therefore
does not burn a number. The counter is one row (`number_sequence`), updated with
`INSERT … ON CONFLICT DO UPDATE`, so a burst of inserts in one unit of work still
gets consecutive values.

### URLs accept either the key or the number

An alias layer rewrites numeric path segments to the canonical key before routing,
so both of these are the same call:

```
/api/cms/v1/bills/bill_7a562ee21fa947e098299d63
/api/cms/v1/bills/189
```

One rule: a numeric segment directly after a known collection segment is an alias
(`accounts`, `customers`, `bills`, `loans`, `emis`, `service-requests`, `disputes`,
`fee-charges`, `settlements`, `authorisations`, `vouchers`, `billing-cycles`,
`upi-handles`). Nested paths work the same way, so
`/api/cms/v1/accounts/147/bills` is a valid request.

`GET /search?q=189` resolves a number without knowing the type and returns the
alias URL with the match:

```
{"query": "189", "match": {"kind": "bill", "number": 189,
 "record_id": "bill_7a56…", "url": "/api/cms/v1/bills/189",
 "account_id": "acc_…", "customer_id": null}}
```

The console's search box accepts a number and opens the owning account; the
account chip shows `A/C #`, and transaction, bill, loan, EMI and request screens
show their numbers instead of truncated keys. Cycles and bills are denormalised
onto each entry (`billing_cycle_number`, `bill_number`) so a ledger row can be
read without a join.


---

## 23. Recent accounts and the customer directory

Two screens make the workspace navigable without searching first.

**Recently viewed accounts.** Every time an account context is loaded, the actor and
the account are recorded in `recent_account_view` — one row per (actor, account),
so reopening updates the timestamp instead of duplicating, and the list is trimmed
to the last twenty. The landing screen shows them as a table (account, customer,
CIF, mobile, program, status, when viewed); every Account 360 screen carries them
as a chip strip above the tabs, so the previous account is one click away while
working on the current one.

**Customer directory.** A table of every customer with the details a desk asks for
first: number, CIF, name, mobile, email, program, the account numbers they hold and
status. It is searchable by name, mobile or CIF, and a row opens the customer.

```
GET /crm/v1/recent-accounts?limit=20     actor from X-Actor
GET /crm/v1/customers?q=&limit=100       directory with accounts
```

Both are per-actor: two operators at the same desk keep separate recent lists,
which is what makes the strip useful rather than noise.


---

## 24. Three dashboards

The console is split by audience, with one switcher at the top of the rail:

| Dashboard | Screens |
|---|---|
| **CRM** | Account 360, Operations, Block Codes, Batch & Events, Service Requests, Access Control |
| **Simulator** | the program list, books, accounts, transactions, time travel, **account actions** and **Policies** |
| **Unhold** | Voice agents, Sessions, Footprint |

Each dashboard hides the other's navigation, so an operator cannot wander into the
simulator while serving a customer. The CRM's switch is the gateway to the other
two.

### Policies

The Policies screen lists every policy attached to a program with its category,
version, status and full JSON values, plus when it took effect. **A policy is never
edited.** "Attach new version" writes a fresh row (version + 1, status `DRAFT`)
against the program; the existing row keeps its values and stays `ACTIVE` until the
new one is activated. There is no PUT or PATCH on a policy — a test asserts both
return 404/405.

Validation runs on creation, so a malformed fee method or an unknown apportionment
component is refused before it can be attached.

### Unhold

Unhold is a separate engine that acts on the CMS through its APIs. The dashboard
shows its own footprint:

* **Agents** — persona, model, languages, intents, sessions, actions, money moved.
* **Sessions** — every call with intent, outcome, sentiment and duration; opening
  one lists the actions the agent took, each with its reference and amount.
* **Footprint** — sessions, containment, escalations, average duration, actions by
  type and money moved, plus a per-agent breakdown.

```
GET /unhold/agents
GET /unhold/sessions?agent_id=&status=&intent=
GET /unhold/sessions/{id}
GET /unhold/footprint?agent_id=
```

Agent actions carry `reference_type` / `reference_id` so a voice action can point
at a service request, an authorisation or an account — the audit link between what
was said and what was done.


## 25. Simulator programs and actions

The Simulator dashboard opens with the **program list** — code, name, product,
interest-free days, GST, policy count and status — so a book is created knowing
which program it lands in.

Under it, an **account actions** panel works on any account in the open
simulation:

| Action | Implementation |
|---|---|
| Temporary card block | `CARD_TEMP_BLOCK` at card level |
| Permanent card block | `CARD_PERMANENT_BLOCK` at card level |
| Temporary account block | `ACCOUNT_TEMP_BLOCK` at account level |
| Convert a purchase to EMI | quote + convert on the oldest unbilled purchase |
| Foreclose a loan | foreclosure quote, then execute |
| Cancel a loan | cancellation under the program's window |

Blocking is the block-code primitive underneath — same expiry, same audit row, same
enforcement — with one obvious button per action instead of asking an operator to
pick an alias:

```
POST /cards/{id}/block?mode=TEMPORARY|PERMANENT
POST /cards/{id}/unblock
POST /accounts/{id}/block?mode=TEMPORARY|PERMANENT
POST /accounts/{id}/unblock
```

Unblocking lifts the temporary codes and **keeps permanent ones**: a fraud block is
not something a back-office button should quietly undo. The response says which
were released and which were kept. Simulated accounts now get a card on creation,
because an account without a form factor cannot exercise any of this.


## 26. Postings, apportionment and channel changes

**Transactions → Postings** is the entry list, with search and filters (code, type,
merchant, narrative, bill status, value-date range) and the columns the desk asks
for: transaction code, type, transaction currency and amount, billing currency and
amount, due, book date, value date, bill status (billed/unbilled) and merchant. No
channel column — channel belongs to the authorisation, not the posting. Each row
has **View**, which opens the full entry.

**Apportionment** is one collapsible row per repayment. Collapsed, the row shows the
repayment, when it was applied, the strategy, the transactions it repaid with their
amounts (`GST ₹45 · GST ₹45 · Fee ₹500 · Principal ₹19,410`) and the total.
Expanded, it lists every repayment line: transaction number, value date,
description, bill, component, original debit, amount applied and what remains.
The detail comes from `debit_impacts` on the apportionment endpoint, so a partial
payment shows the same transaction again on the next repayment with a smaller
remaining balance.

**Channel changes** are one request: `CHANNEL_LIMIT_UPDATE` carries the access
switch and both caps together, because switching a channel on without its limits
(or leaving a stale cap behind when switching off) is the failure this flow exists
to prevent.

**Account actions** now include Temporary Block Card, Permanent Block Card and
Temporary Block Account, each opening a reason form and calling the block endpoints
directly. They are the same block codes as the simulator actions.


## 27. Bill detail

The statement drill-down is a document, not a field dump:

* **Header** — bill number, statement and due dates, cycle, status and whether it is
  the current statement.
* **Amounts** — total due at display size, with minimum due, paid and outstanding
  beside it, and a progress bar showing how much of the bill is settled.
* **How this bill was built** — purchases, EMI principal, fees, interest and GST on
  the right, with previous balance and payments below the rule.
* **Line items** — component chip, description and amount, with two footer rows:
  total billed this cycle and total amount due.
* **Actions** — statement PDF, email preview, re-send (permission-gated), back.

The screen uses its own `.bill-hero` layout rather than the generic two-column
label/value rows the other detail screens use, because an amount plus its
constituents reads as a document summary, not as a key-value list.

### Viewport

Two viewport fixes came out of this screen:

* `html` now paints the canvas colour and `overscroll-behavior-y: none` is set on
  `html, body`. Scrolling past the end of a trackpad page used to bounce and expose
  the browser's white canvas above or below the page; the canvas colour is what shows
  now, and the bounce is off.
* The shell and rail use `100dvh` rather than `100vh`, so a short page fills the
  viewport exactly instead of leaving a scrollbar-sized gap, and the bottom padding
  dropped from 64px to 32px.


## 28. Policy detail — DLS audit and rebuild

Both policy detail screens (deterministic policies and agent policies) were built
ad hoc. Audited against `docs/04-unhold-brand-design-guideline.md` and rebuilt from
one shared set of components.

### What the audit found

| DLS rule | Before | Now |
|---|---|---|
| §3 Typography — page title 22/700, section 15.5/700, eyebrow 11/700/+0.08em | No policy title; the name was a section heading; labels at 10.5px/+0.06em | `.policy-title` 22/700, `.policy-eyebrow` 11/700/+0.08em, section headings 15.5/700 |
| §3 Numeric discipline — tabular figures, right aligned | Parameter values left-aligned in prose boxes | Every value cell is mono, right-aligned and `tabular-nums` |
| §5.3 Status tones — ok / warn / danger / brand / muted | `info` and `plain` tones that do not exist in the guideline | `info` mapped to brand; DRAFT → brand, SUPERSEDED/RETIRED → muted, ACTIVE → ok |
| §2 Tokens | Inline `var(--paper)`, `var(--line-strong)` inside markup | DLS aliases `--surface`, `--border`, `--border-strong`, `--emerald`, `--crimson`; zero inline token styles |
| §4 Elevation & radius | Mixed ad-hoc boxes | 8px cards, `--border` hairlines, `--shadow-sm` |
| §5.1 Evidence | Activation toasted without an operation id | Activation surfaces the `operation_id` and updates the op chip |
| §5.4 Guardrails | Copy/activate as plain buttons | Activate is primary and confirmed; copy is secondary; the immutability rule is stated on the page |

### The layout now

A hero (eyebrow, title, description, program/code/version meta, status and setup
badges, actions), a four-tile KPI strip, then a two-column body: rule parameters or
agent instructions on the left, an **Identity** sidebar on the right (program,
category, setup type, code, version, effective window, supersedes, created/approved),
and a raw JSON disclosure underneath. Agent policies reuse the same components for
instructions, gating criteria, decision slabs and follow-up script.

### A bug the audit surfaced

`humanize()` treated any string starting with `fee_`, `bill_`, `loan_` and similar as
an internal id and returned it verbatim, so ordinary parameter names rendered as
`fee_type` instead of "Fee Type". The guard now requires an id-shaped suffix
(`_` plus 10+ alphanumeric characters), which keeps `bill_73bf…` intact while
humanising `fee_type`, `bill_type` and friends.


## 29. Consumer app and simulated calls

A customer-facing app is served from the same process at **`/app/`**, backed by
`/api/app/v1`. It exists to demonstrate the customer journey — and the inbound call
that the voice agents answer — without telephony.

### Sign-in

Mobile number only, no password and no OTP, exactly as asked. The trade is
explicit: this is a simulation, so the switch `CMS_CONSUMER_PHONE_LOGIN` (on by default in
local and test only) controls it per environment, and the login issues a signed, 12-hour token bound to
one customer. Every read then goes through that token plus an ownership check, so
one customer can never read another's account even though they know the id.

```
POST /api/app/v1/login        { mobile }        -> token + accounts
GET  /api/app/v1/me
GET  /api/app/v1/accounts/{id}/transactions[/{entry}]
GET  /api/app/v1/accounts/{id}/bills[/{bill}]
GET  /api/app/v1/accounts/{id}/loans[/{loan}]
POST /api/app/v1/support/calls[/{id}/messages|/{id}/end]
```

The activity feed shows **one row per event**. A purchase posts a receivable debit
and a merchant-payable credit; the customer only sees the receivable side (plus
reward credits), so nothing appears twice.

### Screens

Login → Home (outstanding, limit usage bar, available credit, next payment or
"statement settled", recent activity) → Activity list with search → transaction
detail → Bills list → statement detail with line items → Loans → loan detail with
the EMI schedule → EMI detail → Support. All mobile-first, 460px column, DLS tokens
and status tones.

### The call

"Call support" creates a `VoiceSession` (`channel=APP_CHAT`, direction inbound) and
the voice agent greets the customer by name. Each message runs through
`agents.runtime.run_agent_turn` with `caller_verified=True`, so the reply is grounded
in the real account: asking "what is my outstanding?" returns the CMS figure, not a
script. Guardrails and tool traces apply exactly as they do on a telephony call.

The bank sees the same session in **Voice Sessions** on the console with the
transcript, actions and confidence — one call record, two views. Ending the call
writes duration and status back to that record.
