# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

Operations staff at a lender (a bank or lending partner running card, credit-line-on-UPI and loan programs). They work in the Unstop Console for hours at a time, on desktop, across many customers, requests and dense financial tables:

- **Support agents** answer customers and raise requests from Account 360.
- **Approvers** check requests someone else raised and approve or reject them. Nobody approves their own.
- **Collections staff** work overdue accounts: contact logs, promises to pay, settlement offers and write-off requests.
- **Risk and fraud leads** handle blocks, disputes and chargebacks.
- **Policy owners and admins** configure programs, policies, block codes and access.

Customers never see the console. They reach the lender through Unhold's voice and chat agents, inbound or by outbound call.

## Product Purpose

Two halves of one product:

- **Unstop** is the system of record for money. **Unstop Core** is the credit management system: ledger, limits, billing, fees, interest, loans, disputes and delinquency. **Unstop Console** is the operations workspace on top of it.
- **Unhold** is the system of record for work. It is the voice and chat agent layer that answers customers and acts on their accounts.

The Vegapay CMS specification describes fee waivers, block-code changes, disputes, provisional credits, settlements, write-offs and limit overrides all happening "through the CRM", but never defines that CRM. Unhold, with Unstop Console behind it, is that missing layer: a voice agent in front, a maker-checker console behind, and a ledger underneath that proves what happened.

The product is currently a **working demo for prospective lenders**. Success means a lender's team watches a real request travel from a customer's words, through policy and approval, to a ledger fact read back on screen, and trusts every step.

## Positioning

- **Execution is proven, not reported.** A request is resolved only when the ledger shows the effect. Every mutation carries an operation ID, a replay returns the first result rather than mutating twice, and voucher IDs are the evidence.
- **Deterministic policy, not model judgement.** Eligibility and routing come from versioned, program-scoped policies evaluated in code. Agents read those policies and their free-text instructions at the start of every session. The AI never decides whether money moves.
- **Built ledger-first.** Double-entry vouchers in integer paise. Authorisation only holds limit; settlement posts. Credit balances move to surplus, a liability, so receivables never go negative.
- **Irreversible states stay irreversible.** Permanent block codes cannot be removed by any path, including approval. A temporary protective block is a separate, straight-through action.

## Operating Context

- **Work:** Home, Account 360, Service Requests, Approvals and Back Office, Collections, Disputes, Account Blocks.
- **Configure:** Programs, Policies (draft, compare and activate versions), Block Code Definitions, Access Control.
- **Monitor:** Audit Trail, Statement E-mails, Batch and Events, Voice Agents, Voice Sessions, Voice Footprint.
- **Sandbox:** Book Simulator, which advances day by day through the real end-of-day and start-of-day batch.
- **Request workflows:** every query, request and complaint is typed from a catalogue. It is either straight-through (STP, completed automatically) or needs approval (NSTP), and carries an owning team, an assignee, an SLA and an escalation level.
- **Outbound campaigns:** pre-due reminders, collections with settlement offers, surplus refunds (capturing the customer's bank account), and dispute forms.
- **Terminology:** Indian lending terms throughout: TAD and MAD, DPD buckets, NPA, OTS, GST split into CGST and SGST, rupees with Indian digit grouping.

## Capabilities and Constraints

- **Stack:** one FastAPI process, SQLite, and a plain JavaScript console with no build step. The console loads `app.js`, then `workbench.js`, then `enhance.js`; later files override earlier functions.
- **Agents:** Google ADK on Gemini, with an inbound coordinator, three specialists and outbound campaign agents. Without a Gemini key, a keyword fallback calls the same tools. Agent tools act only on the account the conversation is about.
- **Access:** with `CMS_ENFORCE_RBAC=1`, every write endpoint needs a role permission. Off by default for local demos. Caller verification (date of birth, father's name or card last four; the outbound live calls' security questions) is on by default; `CMS_REQUIRE_CALLER_VERIFICATION=0` switches it off for now, so nobody is asked (the call stays bound to its one account and every change still needs the caller's yes).
- **Simulated, and must be labelled as such:** statement e-mail delivery, surplus payouts to a bank, outbound telephony and bureau corrections.
- **Not built:** loan applications and onboarding, video KYC, offers, general ledger or core banking mapping, bureau reporting, batch settlement files, real e-mail delivery.
- **Open decisions** (from the spec review):
  - **Telephony:** browser only, or a provisioned phone number. No console voice screen exists yet.
  - **Product line for the demo:** credit card or credit line on UPI. They share the engine but differ in instrument, authentication and disclosure wording.
  - **Gemini access at demo time:** not guaranteed. The current key is on the free tier, with daily request limits.
  - **Customer communications:** whether Unhold or the lender's marketing platform owns customer-facing messages, to avoid contacting the same customer twice.

## Brand Commitments

- **Names:** **Unstop** is the platform. **Unstop Core** is the CMS engine, and **Unstop Console** is the operations workspace. **Unhold** is the voice and chat agent layer. All four are settled.
- **Tagline:** "Deterministic Credit Core & Operations Console."
- **Voice:** precise, authoritative and calm under load. Never decorative or chatty in operational controls: every button names the exact ledger or workflow transition it triggers.
- **Visual rules:** a brand mark and visual identity exist in `docs/04-unstop-brand-design-guideline.md`. Visual rules belong in DESIGN.md, not here.
- **Demo lender:** the fictional "Sunrise Small Finance Bank".

## Evidence on Hand

- **Source specs:** the Vegapay CMS specification, draft v1.00 (`docs/reference/vegapay-cms-spec.extracted.txt`). The Unhold system spec, a requirements proposal, is reviewed in `docs/01-unhold-vegapay-review.md`. Both are pre-build design documents and must not be cited as evidence of capability.
- **Architecture and implementation notes:** `docs/02-two-engine-architecture.md`, `docs/03-cms-implementation.md`, `docs/04-code-review.md`.
- **Demo data:** synthetic data from `cms/seed.py`, plus 12 test customers from `scripts/seed_agent_test_matrix.py` covering every overdue stage. `scripts/repopulate_combinatorial_data.py` instead wipes everything and rebuilds a broad combinatorial dataset.
- **Visual evidence:** screenshots in `docs/screenshots/` and a sample statement PDF at `docs/screenshots/statement-sample.pdf`.
- **Tests:** 275 automated tests covering the ledger, cycles, statements, limits, loans, batch, policies and agents.
- **Do not fabricate:** there are no real lenders, customers, testimonials, usage metrics, pricing or production deployments, and no measured performance figures.

## Product Principles

1. **Unstop owns money, Unhold owns work.** Each is the system of record for its half. Nothing reports success until the authoritative side shows the effect.
2. **Policy decides, the model talks.** Eligibility, amounts and routing come from versioned, audited policy evaluated in code. The AI explains and gathers; it never decides whether money moves.
3. **Every number reconciles.** Exact to the paisa, traceable to a voucher, and safe to replay.
4. **Two people for every change.** Maker-checker and the audit trail apply to everything that moves money or changes a rule.
5. **Show real work honestly.** A demo thread runs end to end on real state, including the negative cases (a rejected approval leaves no ledger entry). Anything simulated says so.
