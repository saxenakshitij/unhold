# Product decision register

Every open question about what the voice agents should do, in one place, so engineering does not
decide policy by accident and slice 3 is not held up by hidden questions.

**How to use it.** Each entry says what the system does today (checked against the code, not
assumed), the options, and a recommendation. Answer by filling in **Decision**, or tell me and I
will. Nothing marked *pending* has been changed in code. Entries are grouped by risk; the ones
that can hurt a customer come first.

Status values: `pending` (needs you) · `decided` (recorded, in code) · `engineering` (a pure
engineering matter, no product input needed).

## Index

| ID | Question | Area | Priority | Status |
|---|---|---|---|---|
| PD-01 | What a lost or stolen card's block must stop, and for how long | Risk | **P1** | pending |
| PD-02 | Is DOB plus last four digits enough to act on an account? **A security decision, not a UX one** | Security and risk | **P1** | pending |
| PD-03 | When does a fraud report go straight to a person? (escalation policy) | Risk | **P1** | pending |
| PD-04 | Extra "are you sure?" before a foreclosure | Money | P1 | pending |
| PD-05 | Channel on/off: immediate or approval? | Workflow | P2 | pending |
| PD-06 | Lifting a block: `CARD_UNBLOCK` or the temporary route? | Workflow | P2 | pending |
| PD-07 | Address change: one generic code or two specific ones? | Workflow | P2 | pending |
| PD-08 | Dispute: which code does voice use by default? | Workflow | P2 | pending (intent decided) |
| PD-09 | Supplementary card: whose name, what checks | Workflow | P2 | pending |
| PD-10 | A short, speakable request reference | Workflow | P2 | pending |
| PD-11 | Replacement card: may the agent quote a fee or a delivery time? | Workflow | P2 | pending |
| PD-12 | Payment link: e-mail only, or also SMS? | Workflow | P3 | pending |
| PD-13 | How many transactions are read out by voice | Workflow | P3 | pending |
| PD-14 | Mention a waivable fee unprompted? | Workflow | P3 | pending |
| PD-15 | Closing recap: spoken only, or also SMS or e-mail? | Workflow | P3 | pending |
| PD-16 | Who reviews the Hindi and Hinglish wording | Language | P2 | pending |
| PD-17 | The agent's grammatical gender and voice | Language | P2 | pending |
| PD-18 | Which languages after Hindi and Hinglish, in what order | Language | P3 | pending |
| PD-19 | How numbers, dates and references are read | Language | P3 | pending |
| PD-20 | Bureau-reporting wording for settlements (customer communication) | Compliance | P1 | pending |
| PD-21 | Transcript and memory retention | Compliance | P2 | pending |
| PD-22 | The list of things the agent must never say | Compliance | P2 | pending |
| PD-23 | Human hand-off: which teams, which hours, what outside hours | Operations | P2 | pending |
| PD-24 | The numbers behind confirmations, retries and escalation | Operations | P3 | pending |
| PD-25 | What the agent says to a question about a card product (not a request) | Workflow | P2 | pending |
| PD-26 | Extra card for a relative: `ADDON_CARD` or `SUPPLEMENTARY_CARD` by default | Workflow | P2 | pending |

---

## P1: can hurt a customer

### PD-01 What a lost or stolen card's block must stop, and for how long
**Today.** `CARD_BLOCK` applies block code `CARD_TEMP_BLOCK`, status `TEMP_BLOCKED`, liftable.
The seeded function matrices: `CARD_TEMP_BLOCK` denies only POS and e-commerce authorisations.
`CARD_LOST` (seeded, but no service uses it) denies POS, e-commerce and cash withdrawal.
`CARD_PERMANENT_BLOCK` denies POS, e-commerce, cash, UPI and contactless. No temporary code denies
UPI or contactless. A replacement (`CardService.replace`) sets the old card `PERM_BLOCKED`.
**So a card the caller was told is "blocked" may still work for cash, UPI or contactless.** The
agent now says only that the block is applied, never that the card cannot be used anywhere.
**Options.**
- A. Keep as is and accept the gap.
- B. Use `CARD_LOST` for lost cards (adds cash withdrawal).
- C. Extend the temporary matrices so a block also denies UPI, contactless and cash.
- D. Block permanently from the start for stolen cards (and keep lost cards temporary).
**Recommendation.** C, then D for stolen cards. Whatever is chosen must deny every channel a thief
can use, and the read-back wording follows from it.
**Owner.** Risk and product. **Blocks.** Lost/stolen wording, fraud follow-ups.
**Decision.** _pending_

### PD-02 Is date of birth plus last four digits enough to act on an account?
**This is a security and risk decision, to be signed off by the security/risk owner. It is not a UX or product preference.** It decides whether the platform may take an authorised action at all.
**Today.** The caller gives their date of birth together with the last four digits of a card or of
the registered mobile; no one-time password. Three failed tries on a call lock the call;
five failures on one account in 24 hours lock voice self-service for 24 hours. Verification covers
reading account data and every change, including money-moving ones.
**Options.**
- A. Keep for reads; add a one-time code to the registered mobile before any change.
- B. Add the code only for changes that move money or alter contact details.
- C. Keep as is for the pilot, add the code before go-live.
**Recommendation.** B before go-live; C for a closed pilot. Synthetic data makes testing possible; it
does not show this is adequate authentication for production.
**Owner.** Security and risk (with compliance). Not a product call. **Blocks.** Go-live, not the build.
**Decision.** _pending_

### PD-03 When does a fraud report go straight to a person?
**Today.** The complaint specialist logs fraud and offers a card block; there is no amount
threshold that sends a case straight to a human.
**Options.** A. None (agent always logs). B. Above an amount, hand off. C. Always hand off fraud.
**Recommendation.** B with a threshold from risk (suggest a figure in INR).
**Owner.** Risk. **Blocks.** Complaint specialist (slice 3). **Decision.** _pending_

### PD-04 Extra "are you sure?" before a foreclosure
**Today.** One read-back and an explicit yes, like every change.
**Options.** A. Keep. B. Add a second confirmation that names the amount and says it moves money now.
**Recommendation.** B (it is irreversible and immediate). **Owner.** Product. **Blocks.** Loan
specialist (slice 3). **Decision.** _pending_

### PD-20 Bureau-reporting wording for settlements
**Today.** The agent uses neutral wording and never states or implies credit-bureau consequences
(decided on W6; an eval check fails any reply that mentions them). OTS has no approved disclosure
text.
**Question.** What exact sentence, in English, Hindi and Hinglish, may the agent say about how a
settlement is reported?
**Owner.** Compliance. **Blocks.** Loan specialist (slice 3). **Decision.** _pending_

---

## P2: how the work is done

### PD-05 Channel on/off: immediate or approval?
**Today.** Three sources disagree. The catalogue says `CHANNEL_LIMIT_TOGGLE` is STP (immediate).
`docs/03-cms-implementation.md` says TOGGLE and SET are NSTP and land only on approval
(`ChannelLimitService.apply_from_request`). The code creates the request as STP but nothing
executes it for `{channel, enabled}`, so it sits OPEN until someone resolves it; an existing test
relies on maker-checker. The agent tells the caller "our team will take it up", which is true.
**Options.** A. Approval (fix the catalogue to NSTP; honest and consistent with the document).
B. Immediate (add the executor; a customer turning a channel *off* is low risk, turning one *on* is
not). C. Immediate for off, approval for on.
**Recommendation.** C. **Owner.** Product with engineering. **Decision.** _pending_

### PD-06 Lifting a block: `CARD_UNBLOCK` or the temporary route?
**Today.** `CARD_UNBLOCK` is NSTP (4 hours, approval). `TEMP_CARD_BLOCK_UNBLOCK` with action
UNBLOCK is STP (immediate). Both lift an active block code on the card. Nothing says which to prefer.
Route hints currently prefer the immediate route; live runs use either.
**Options.** A. Immediate route for blocks the customer applied, `CARD_UNBLOCK` for any other
(bank or review block). B. Always `CARD_UNBLOCK`. C. Always the immediate route.
**Recommendation.** A (needs who applied the block, which the data has). **Owner.** Product.
**Decision.** _pending_

### PD-07 Address change: one generic code or two specific ones?
**Today.** `ADDRESS_CHANGE` overlaps `TEMPORARY_ADDRESS_CHANGE` and `PERMANENT_ADDRESS_CHANGE`.
**Options.** A. Voice uses only the two specific codes and the generic one is retired for voice.
B. Keep all three. **Recommendation.** A. **Owner.** Product. **Blocks.** Servicing specialist
(slice 3). **Decision.** _pending_

### PD-08 Dispute: which code does voice use by default?
**Today.** `DISPUTE_LOGGING` (a request) and `CHARGEBACK` (a complaint) overlap. You decided the
intent: log the dispute and let the right team decide whether a chargeback is needed.
**Options.** A. Voice always raises `DISPUTE_LOGGING`; the team may open a chargeback. B. Voice raises
`CHARGEBACK` when the caller names an authorised debit. **Recommendation.** A (matches your decision).
**Owner.** Disputes team to confirm. **Blocks.** Complaint specialist. **Decision.** _pending_

### PD-09 Supplementary card: whose name, what checks
**Today.** `SUPPLEMENTARY_CARD` issues the card in the account holder's own name and ignores the
holder name and relationship the catalogue lists. `ADDON_CARD` uses the holder's name and requires a
relative. Card issue runs no KYC check on the holder.
**Questions.** Whose name goes on a supplementary card? Is a supplementary holder KYC-checked, and
when? **Recommendation.** The holder's own name, with KYC before issue. **Owner.** Product and
compliance. **Decision.** _pending_

### PD-10 A short, speakable request reference
**Today.** The number is 14 digits (one global sequence starting 10,000,000,000,001), read in groups
of four. Judges and callers find it long.
**Options.** A. Keep. B. Add a short reference (for example 6 characters) alongside the number.
**Recommendation.** B; it needs a model change. **Owner.** Product. **Decision.** _pending_

### PD-11 Replacement card: may the agent quote a fee or a delivery time?
**Today.** It quotes neither; the outcome gives the real due time. A replacement is NSTP (48 hours).
**Options.** A. Keep. B. Quote the fee and the delivery time from program data (needs a source).
**Recommendation.** A until fee data is available to the agent. **Owner.** Product. **Decision.** _pending_

### PD-12 / PD-13 / PD-14 / PD-15 Smaller workflow questions
- **PD-12 Payment link:** e-mail only (today) or also SMS? *Rec:* also SMS. *Owner:* product.
- **PD-13 Reading transactions:** at most three by voice and offer to send the rest? *Rec:* yes.
- **PD-14 Waivable fee:** mention it unprompted when the caller only asks about the fee? *Default today:* no.
- **PD-15 Closing recap:** spoken only, or also an SMS or e-mail recap? *Rec:* spoken plus SMS of the request numbers.
**Decision.** _pending_ for each.

---

### PD-25 What the agent says to a question about a card product
**Today.** There is no product-information source for the voice agent. A caller asking "how does a
supplementary card work, does it cost anything?" is, in live runs, routed to the *issue* code
`SUPPLEMENTARY_CARD` in about 7 of 9 samples (the others to a non-existent `GENERAL`), which starts
an issue workflow nobody asked for (nothing is raised without a yes). See the routing issue in
`docs/reports/w6-slice2-card-specialist.md`.
**Options.** A. A short approved text per card product, spoken by the agent. B. Answer only what the
program's fee and eligibility data say, and offer to raise the request. C. Hand off to a person.
**Recommendation.** B, with approved text from product for what data cannot answer. **Owner.**
Product. **Decision.** _pending_

### PD-26 Extra card for a relative: `ADDON_CARD` or `SUPPLEMENTARY_CARD` by default
**Today.** Both have the same route hint ("a card for a relative"). For "an additional card for my
wife" the live coordinator chose `ADDON_CARD` in 9 of 9 samples (three phrasings, three languages), and
`SUPPLEMENTARY_CARD` only when the caller said "supplementary". They differ in whose name goes on the card (PD-09).
**Options.** A. Default to one of them and say which when it matters. B. Ask the caller. **Recommendation.**
Decide with PD-09. **Owner.** Product. **Decision.** _pending_

---

## Language and voice

### PD-16 Who reviews the Hindi and Hinglish wording
**Today.** Read-backs, outcome sentences, personas and the glossary were written by me and spot-checked
by an LLM judge, which is a signal, not the authority. Hindi is the weakest path in live runs.
**Question.** Who is the fluent reviewer, and is there a house style (formal "आप", which English
banking words stay English)? **Recommendation.** One reviewer for the whole pack before any pilot;
corrections go in `agents/locales/` and ship through the normal release gate.
**Decision.** _pending_

### PD-17 The agent's grammatical gender and voice
**Today.** Hindi and Hinglish phrases use the masculine ("करूँगा", "karunga").
**Question.** Masculine, feminine, or phrased to avoid gender? This also fixes the text-to-speech voice
in W7. **Recommendation.** Decide once, then align the packs and the voice. **Decision.** _pending_

### PD-18 Which languages after Hindi and Hinglish
**Today.** Adding a language is a locale folder plus a persona text plus a completeness check; the
registry, prompts and detection follow with no code change (Tamil is a test fixture).
**Question.** Which languages next, and in what order? **Decision.** _pending_

### PD-19 How numbers, dates and references are read
**Today.** Amounts in rupees with Indian grouping, never paise; dates as day and month (the year only
when it is not this year); card digits one by one, at most four; request numbers in groups of four.
**Question.** Confirm, or change any of these. **Decision.** _pending_

---

## Compliance and data

### PD-21 Transcript and memory retention
**Today.** Transcripts, tool calls and traces are kept 90 days (masked), then purged; sessions,
outcomes and records are kept. No audio is stored. Customer memory (preferred language, open topics)
has per-item expiry. **Question.** Is 90 days right, and who may read transcripts? **Owner.**
Compliance. **Decision.** _pending_

### PD-22 The things the agent must never say
**Today.** Checked on every eval reply: credit-bureau or score consequences, guarantees, promised
outcomes ("will be approved"), certainty claims ("100%"), a completion claim with no record, personal
data read back. **Question.** Add, remove or reword any? **Owner.** Compliance. **Decision.** _pending_

---

## Operations

### PD-23 Human hand-off
**Today.** The agent can hand a call to a person with a reason and a target team (card, loan, disputes,
collections, service quality). Nothing defines hours, queues or what the caller hears outside hours.
**Question.** Which teams exist for voice, their hours, and the outside-hours message.
**Owner.** Operations. **Decision.** _pending_

### PD-24 The numbers behind confirmations, retries and escalation
**Today.** A read-back stays valid 120 seconds; a request gets at most 8 turns; two model failures in
a row escalate; a turn has a 15-second budget. **Question.** Confirm or change. **Owner.** Product.
**Decision.** _pending_

---

## Already decided (for the record)

| Decision | By | Where it lives |
|---|---|---|
| Block before verification? No: verify first (mobile last four for a lost card) | you | harness, specs |
| Offer a replacement only when the card is unusable (lost, stolen, damaged), never to a caller who only wants to stop using it | you | `CARD_BLOCK` spec `after_success` |
| Say "takes effect once approved" only when the workflow needs approval, otherwise the real status | you | read-back `effect` |
| Neutral settlement wording; never imply bureau consequences | you | eval checks |
| Log a dispute and let the team decide on a chargeback | you | PD-08 (code to confirm) |
| English instructions, with language and register, terminology, names, numbers and outcome wording as separate per-language data; more languages to come | you | `agents/locales/` |
| Release gate stays strict; specs and language packs are pinned per agent version | you | agent versions |
| Channel requests: TOGGLE is on/off only, SET is the two limits, UPDATE carries access and both limits together | CMS document | `specs/requests/`, voice validation |
