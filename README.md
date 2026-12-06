# Unhold — Credit Management System & Operations Console

API-first credit management system (**Unhold Core**) for credit-card, loan, and
credit-line-on-UPI programmes, paired with the **Unhold Console** for support,
approvals, maker-checker governance, and operations.

Synthetic data only. No live customer accounts, no PAN/CVV/PIN storage.

## Quick start

```bash
make reset     # drop + seed client, products, programs, policies, scenarios
make run       # http://127.0.0.1:8010/console/
```

* Console — <http://127.0.0.1:8010/console/>
* API docs — <http://127.0.0.1:8010/docs>
* Tests — `make test`
* Ledger & limit integrity — `make verify`
* Brand & Dashboard Design Guideline — [docs/04-unhold-brand-design-guideline.md](docs/04-unhold-brand-design-guideline.md)

## What is inside

**Hierarchy** — Client (bank) → CustomerRelationship → Customer (one per
program) → Account. Product (CREDIT_CARD / CREDIT_LINE / PREPAID_CARD) → Program
("Sapphiro Credit Card") → policies, block codes, accounts.

**Authorisation and settlement are separate events.** An authorisation places a
limit hold and posts nothing. Only a settlement creates ledger entries. Principal
enters the principal sub-ledger only after settlement.

**Ledger** — one voucher per financial event, balanced journal lines, and a
single common ledger. Thirteen ledger codes, each with its own book: principal,
EMI principal, repayment and surplus (both liabilities), fee and charge income,
EMI interest, three GST codes, plus two system accounts so every voucher
balances.

**Statements come from cycles the client publishes.** Each program carries a
`BILLING_CYCLE` policy listing the dates on which statements may be generated;
the console is a picker over that list. A statement takes its cycle's
transactions, sums their **due amounts** into TAD, computes MAD, and prints all of
them in a PDF. Due amount exists only in the main ledger - individual ledgers
record debits, credits and balances, not what the customer owes.

**Refunds are settlements.** A refund is written to the settlement table against
the original, then posts back to principal. A credit balance from a refund or an
overpayment is swept into `SURPLUS` — a liability — so receivables never run
negative and the customer's money is never a negative asset.

**Code review** — findings and fixes in `docs/04-code-review.md`.

**Three dashboards** — CRM (Account 360 and operations), Simulator (books, time
travel, policies) and Unhold (voice agents, sessions, footprint).

**Account 360** — tabs for overview, ledgers, transactions, statements, rewards,
loans, form factors, channels and requests, with a detail screen behind every list.

**Consumer app** — `/app/` sign-in by registered mobile, account views and a simulated support call answered by a voice agent.

**Numeric ids** — every record gets a globally unique number, usable in URLs as an
alias for its key (`/bills/189`) and searchable via `GET /search?q=`.

**Channel limits** — POS, contactless, online, UPI and ATM caps, changed only
through an approved request.

**Catalogue and work** — every query is answered, logged and typed; requests and
complaints carry a workflow (STP/NSTP), an owning team and a resolution that only
a team member can give.

**Simulator** — a sandbox book that advances day by day through the real EOD/SOD
batch and generates statements at cycle ends.

**Loan programs** — personal, auto and home loans are books of their own with
configurable interest day counts; a loan policy on a card program is an EMI
offering instead.

**Limits** — ten parameters (total, used, cash used, Open To Buy, Cash Open To
Buy, authorisation / dispute / surplus / EMI holds, surplus) with the four
transitions and a policy deciding whether fees and interest consume limit.

**Repayment apportionment** — a program policy chooses strict priority order or
billing-cycle-first; both use taxes → fees and charges → EMI interest → EMI
principal → cash principal → principal, FIFO within each tier. Every application
is recorded against the bill, cycle, component and receivable ledger.

**Delinquency** — DPD per bill, with bucket balances split into principal, EMI
principal, EMI interest, fees, charges and GST; payments appropriated tax first.

**Batch** — nine end-of-day and start-of-day jobs with per-day-type sequences
(normal, billing cycle end, payment due date, real due date). End of day runs at
23:59:59; start of day is refused until it completes.

**Policies are atomic and program-scoped** — one per fee, one per waiver type,
optional loan / foreclosure / cancellation policies. No policy means the action
is not available; there is no global default.

**Fees** — ten types. LPC is slab-only and financial charge is
percentage-of-overdue-only; the rest are configurable. Every fee posts CGST+SGST
(or IGST) on the same voucher.

**Waivers** — fee, charge and EMI interest waivers are logged reversals of income,
permitted only by the matching program policy.

**Interest** — revolving interest is the *financial charge*. The end-of-day job
`FC_ACCRUAL` accrues it daily, off the ledger, at `percentage_bp / 365` on
PRINCIPAL + CASH_PRINCIPAL (fees and GST excluded). It skips NPA accounts and any
account whose block code stops `INTEREST_ACCRUAL`. `FC_LIQUIDATION` posts the
accrued amount at billing-cycle end as a FINANCIAL_CHARGE fee, with its GST on
the same voucher. EMI interest is
separate: it is fixed when the loan is booked and posted with each instalment.

**Disputes** — a dispute places a hold on the disputed amount and moves through
investigation stages. Resolution, full or partial, goes either way: merchant
liable releases the hold; customer liable puts the debit back on the ledger. Each
step is a recorded operation.

**Rewards** — a `REWARDS` program policy sets the earn rate per ₹100, the value
of a point, the minimum redemption and the excluded transaction types.
Redemption posts a statement credit.

**Collections** — a queue by DPD bucket, with contact logs, promises to pay (one
open at a time; promises past their date are marked BROKEN), assignment, notes,
OTS and write-off requests.

**Work ownership** — every service request carries an owning team, an assignee,
an SLA due time (ON_TRACK / AT_RISK / BREACHED) and an escalation level.
Approvers see an effect preview first. Bulk approval enforces maker-checker:
nobody approves their own request.

**Policy maker-checker** — a new policy version is a draft. Someone other than
the drafter activates it or rejects it, and versions can be diffed.

**Audit** — every mutation is an Operation row (actor, payload, result), browsed
in the Audit trail and the activity drawer and exportable as CSV.

**Request eligibility drives the agents** — every SERVICE_REQUEST policy carries
one eligibility section: overdue status, worst DPD, cycle spend and count, account
age, utilisation, restrictive block codes, an open duplicate, a cooling-off
period, and request-count and amount caps over a window. Each policy also carries
free-text agent instructions. `cms/services/agent_brief.py` turns all of this into
the sentences the agents read at the start of every session; the policy screen
previews the same text live. Activating a version is what changes agent behaviour.
The new request types are card upgrade (along the policy's variant path, with
approval), domestic/international usage on or off, statement re-send (capped), and
address update (cooling-off period). Inbound callers are verified by the
voice harness (any one of date of birth, father's name or the last four digits of a card) before
any account information or action, unless `CMS_REQUIRE_CALLER_VERIFICATION=0` (no authentication
for now: nobody is asked; the call stays bound to its one account and every change still needs a
read-back and a yes).

**Outbound calls** — two more CAMPAIGN policies. `CAMPAIGN_SURPLUS_REFUND` queues
a call when a surplus has sat unused past `min_surplus_age_days` (7); the
start-of-day job `SURPLUS_REFUND_SCAN` runs this check on every business date, last
in each day type. The agent
captures the beneficiary bank account (IFSC and account number validated, stored
masked) and raises a SURPLUS_WITHDRAWAL request for approval. `CAMPAIGN_DISPUTE_FORM`
queues a call as soon as a dispute opens. The agent completes the dispute form:
reason code, description, whether the card is with the customer, and merchant
contact. Staff can do either step by hand from the Voice Agents queue or the
dispute page.

**Card blocks skip policy; loans need it** — card block and unblock requests
(temporary, permanent and fraud) never look up a policy, so they go through in
real time. Loan conversion and foreclosure, by quote or request, are refused
unless an active `SR_PERMISSIBLE_LOAN_CONVERSION` / `SR_PERMISSIBLE_LOAN_FORECLOSURE`
policy allows them.

**E-mail change needs an OTP** — `POST /accounts/{id}/otp/email-change` texts a
6-digit code to the registered mobile (10-minute expiry, 5 tries, 3 sends per 15
minutes). The code is stored as a keyed hash, never in the communications log; the
response carries `dev_code` only in local and test environments. The CONTACT_UPDATE
or EMAIL_ADDRESS_CHANGE request is accepted only with a verified challenge for that
exact address. Mobile number change has no OTP flow yet.

**Fraud alert and card activation calls** — `CAMPAIGN_FRAUD_ALERT` screens every
approved authorisation: above a minimum amount and either a multiple of the
customer's 90-day average, a share of the limit, or a high-risk MCC. A match queues
a call; "not me" blocks the card for good and opens a fraud complaint.
`CAMPAIGN_CARD_ACTIVATION` queues a call for cards issued 3–60 days ago and still
not active.

**Offers** (Work → Offers, `offers` RBAC module) — credit limit increase, EMI
conversion of a recent purchase, and a personal loan on the existing relationship.
Each type needs its OFFER policy (`OFFER_CREDIT_LIMIT_INCREASE`,
`OFFER_EMI_CONVERSION`, `OFFER_PERSONAL_LOAN`) for sizing and eligibility; without
one, generation is refused. Generated offers can be sent to an outbound
`OFFER_INTIMATION` campaign. Accepting books the limit increase, the EMI conversion
or the loan; offers expire on their `valid_until` date.

**Care signals and agent confidence** — bereavement, vulnerability, hardship,
third-party pressure and self-harm signals are raised by staff (Account 360 → Flag
care need) or by the voice agents, which also detect them in what the customer
says. While a signal is open, reminder, collections, offer and activation calls are
held. Each agent turn is scored for confidence; two low turns in a row
(below `CMS_AGENT_MIN_CONFIDENCE`, default 60) or a care signal hands the call to
a person. A chat turn that gets no answer from the model within
`CMS_AGENT_TURN_TIMEOUT_S` (default 90 seconds) returns `AGENT_TIMEOUT` (504).

**Languages** — the agents speak English, Hindi, Hinglish, Punjabi, Haryanvi,
Marathi, Bengali, Tamil, Kannada and Telugu (`cms/domain/languages.py`). Each turn
uses, in order: a language the operator forced (`language` on `/unhold/chat`, or
`?language=` on the live websockets), the language of the customer's message, the
one already in use on the session, the customer's saved preference, then English.
The preference is set from Account 360 (language chip or More actions → Change
language), by `PUT /accounts/{id}/language`, or by the agent when the customer asks,
and applies to every product under the same relationship. Care signals are also
caught in these languages, and the scripted care replies are spoken in the
customer's language (`agents/multilingual.py`; these texts still need review by
native speakers). Gemini Live uses each language's own speech locale; Haryanvi has
none, so it uses Hindi speech with Haryanvi wording. Without a Gemini key, the
fallback engine still replies in English.

**Statement e-mails** — the only communications log. Each statement e-mail is
logged with its delivery status and can be resent.

**Voice agent platform storage** — inbound agents are defined in
[docs/agents](docs/agents/README.md) and seeded by `make reset` (one `voice_agent` each,
with an ACTIVE `agent_version` v1 built from its sheet). Behaviour lives in
`agent_version.config`; a released version never changes in place, and activating a new
one needs a passed evaluation run and a second person. Every call stores masked turns,
tool calls (with arguments, outcome, latency) and spans. Verification is DOB plus the last
four digits of a card or the registered mobile, three attempts per call. Transcripts are
purged after `CMS_TRANSCRIPT_RETENTION_DAYS` (default 90); summaries and actions stay. No
raw audio is stored. Each agent's prompt is ten versioned components
([agents/prompts](agents/prompts/README.md)); a version pins the exact component ids
(shared ones included), so a shared change reaches an agent only through its own
evaluated, second-person-approved release. The console's **Agent Prompts** screen shows
the pins, releases, who is behind on shared components, and a live preview of the exact
prompt (same assembly as the runtime, read-only and masked). `python scripts/check_agent_sheets.py --db` checks the sheets, the
database and the catalogue agree.

> **Upgrading:** the voice tables gained columns and there are no migrations yet. Run
> `make reset` (it drops and re-seeds the demo database).

**Voice harness** (`agents/harness`, `POST /unhold/chat` with `mode: HARNESS`) runs a call turn
by turn: a coordinator model classifies what the caller said, the harness decides, a specialist
model with its allow-listed tools does the work, and the harness checks the result against the
database before anything is said. The models choose intent and wording; the harness owns every
decision with consequences:

* **Routing** comes from the owned codes of the ACTIVE agent versions, never from a model-named
  agent. The coordinator is told the vocabulary (built from who owns what); each specialist is
  told its own exact codes.
* **Verification** is enforced by the harness: nothing is routed until the caller has given any one
  of their date of birth, father's name or the last four digits of a card (PD-02). The utterance
  that carried them is replaced in storage; nothing is held between turns. With
  `CMS_REQUIRE_CALLER_VERIFICATION=0` the harness marks each call verified for its one account
  instead (method `NOT_REQUIRED`) and never asks (PD-32).
* **Confirmation**: a change is read back, and only the one pending confirmation can be answered
  with a yes, by id. The caller's own words must contain an affirmative (English, Hindi,
  Hinglish), whatever the model says. The *harness* then runs the confirmed write with the exact
  arguments stored with the confirmation. The request is checked (code, waiver parent, program
  policy, required fields) *before* the caller is asked to confirm.
* **Success is believed only when an `operation` row says COMPLETED.** The outcome of a change is
  stated in fixed words built from the database (what it was, its number, done or waiting for
  approval); a model never words it.
* **One shared deadline per turn** (15 s) bounds every step; a retry only starts if time remains.
  A write that outlives the turn is reconciled against the operation record on the next turn
  (completed, still processing, failed and safe to retry under the same key, or uncertain and
  handed to a person), never retried blindly.
* **Turns are serialised by the database** (a lease and a session version), so several workers
  cannot process the same call at once.

Inbound calls are always on the harness (`mode` INBOUND is an alias for HARNESS; there is no
keyword fallback, so no model key means a 503). Live inbound voice (`/live`, mode INBOUND or
HARNESS_LIVE) is a Gemini Live agent that only speaks and listens and relays every utterance to the
harness (`agents/voice/live_relay.py`, `docs/voice.md`). The outbound campaign agents still use the
older runtime until W10.

**What a specialist knows.** Four kinds of data, each versioned and pinned by the agent
version that was released with it, so a change reaches callers only through a new version, an
evaluation and a second approver:

* `docs/agents/*.md` the agent sheets (scope, owned codes, tools).
* `agents/prompts/` behavioural instructions, in English, shared across languages.
* `specs/requests/<CODE>.yaml` one specification per request: the customer's problem, what to
  collect and from where, the workflow, the decision rules, the read-back, how each outcome is
  worded. They guide the agent; the policy engine and `ServiceRequestService.validate` stay the
  authority, and tests prove each spec's examples pass or fail validation as stated.
* `agents/locales/<language>/` everything a caller reads or hears: fixed phrases and outcome
  sentences, spoken request names, read-back templates, a glossary, number and date rules. Adding
  a language is a folder, a persona prompt and a passing completeness check; no code changes.

**The read-back is the harness's, not the model's.** Before a change the caller hears a
sentence built from the *stored* arguments of the pending confirmation and the locale's
template, so they confirm exactly what will run, with amounts, dates and digits rendered by the
locale.

**Evaluation.** Cases live in `evals/<agent>/*.yaml` and are scored on six dimensions: intent,
workflow, tools, policy, resolution, conversation. `make eval` replays them on a scripted model
through the real harness on a fresh database; `make eval LIVE=1` uses Gemini and a rubric judge
that scores correctness and naturalness separately (costs money). `.venv/bin/python
scripts/check_agent_sheets.py` checks the sheets, locale packs and specs together.

`python scripts/harness_smoke.py` plays five short conversations against the real model (needs
`GEMINI_API_KEY` in `.env`; it costs a few cents) and prints routing, tools, real token counts
and estimated cost per turn. The tests use a scripted model through the real ADK runner, real
tools and the real checkpoint, so they need no key.

## Console

Grouped rail (Work / Configure / Monitor / Sandbox) with hash routes
(`#/home`, `#/support/<account>`, `#/collections/<account>`, `#/disputes/<id>`),
breadcrumbs, a ⌘K (or `/`) command palette, an activity drawer, dark mode and a
collapsible rail. Modules a role cannot use are hidden from the rail; opening one
directly shows a permission screen. The Home page lists what needs attention for
the current operator.

The scripts load in order `app.js` → `workbench.js` → `enhance.js` → `offers.js`. The later
two override functions from `app.js` by assignment, and `enhance.js` calls
`boot()`. Forms prefixed `x-` are handled in `workbench.js` / `enhance.js`.

## Conventions worth knowing before reading code

* Money is **integer paise** with a `_paise` suffix, everywhere.
* Mutations accept `Idempotency-Key` and return `operation_id`;
  `GET /operations/{id}` reads back what actually happened.
* Errors are `{"error": {"code", "message", "details"}}` with stable codes,
  including request validation (`VALIDATION_FAILED`).
* With `CMS_ENFORCE_RBAC=1`, every write endpoint needs a role permission listed in
  `cms/core/permissions.py`. A new write route that is not in that table is refused,
  and a test fails until it is added.
* Agent tools only act on the account the call is about.
* Permanent block codes cannot be removed by any code path.

## Layout

```
app.py               app factory; two API namespaces; static console
cms/core/            config, db, money, ids, errors, UTC timestamp type
cms/domain/          enums, chart of accounts, fee type registry
cms/models.py        persistence
cms/models_agent.py  voice agent platform: versions, prompts, tool traces, memory, evals
agents/prompts/      bootstrap prompt components (version 1), shared + one folder per agent
cms/services/        one module per business concern
cms/api/             HTTP surface + serialisers
cms/seed.py          reproducible synthetic client, programs and scenarios
crm/api.py           service requests + support context
crm/web/             console (index.html, app.js, workbench.js, enhance.js, styles.css, workbench.css)
cms/tests/           397 tests: ledger, limits, billing, loans, security, policies
docs/                specification review, architecture, implementation notes
```

## Documentation

| Document | Contents |
|---|---|
| [docs/01-unhold-vegapay-review.md](docs/01-unhold-vegapay-review.md) | Review of the Unhold spec and the CMS product spec: mapping, 18 gaps |
| [docs/02-two-engine-architecture.md](docs/02-two-engine-architecture.md) | CMS ⇄ Unhold boundary and API contract |
| [docs/03-cms-implementation.md](docs/03-cms-implementation.md) | Hierarchy, ledger, policies, invariants, omissions |
| [docs/reference/](docs/reference/) | Extracted text of both source PDFs |

## Not built

Application, lead, applicant, vKYC, offer, general ledger/CBS mapping, bureau
reporting, batch settlement, and real e-mail delivery (statement e-mails are
simulated).
See `docs/03-cms-implementation.md` §12.
