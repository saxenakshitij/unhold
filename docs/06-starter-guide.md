# Unhold — Starter Guide (Operations Console & Consumer App)

> Benchmarked against **Stripe Dashboard**, **Linear**, and **Ramp** onboarding playbooks — designed so any bank operator, product manager, or hackathon judge can run every core and voice AI workflow in under **5 minutes**.

---

## 1. The 30-Second Mental Model

Unhold consists of **two live surfaces** powered by one **Double-Entry Core Credit Engine (`DR == CR`)** and **Google ADK + Gemini Live** voice agents:

| Surface | URL | Who Uses It | What It Does |
| --- | --- | --- | --- |
| **Operations Console** | `/console/` | Bank teams (11 RBAC personas) | Account 360 servicing, NSTP approvals, Collections, Offers, Policies, Inbound & Outbound Voice Studios, Book Simulator |
| **Consumer App** | `/app/` | Cardholders & Loan Customers | Mobile banking app with balances, transactions, bills, loans/EMIs, **live inbound multilingual voice support**, and **WhatsApp-style incoming outbound calls** |
| **API Docs** | `/docs` | Engineers & Integrators | Full OpenAPI / Swagger reference for Core CMS, CRM, Offers, Collections, and Voice APIs |

---

## 2. Signing In & Choosing a Persona

When you open `/console/`, you land on the **Console Login Gate**:
- **Standard Login**: Enter any work email or username (e.g. `admin@unhold.bank` or `priya.sharma`) with the workspace demo password **`unhold2026`**.
- **1-Click Persona Directory**: Filter by department (`Admin & Ops`, `Support & Risk`, `Collections`, `Offers & Voice`, `Product & Audit`) and click any seeded user card to sign in instantly.
- **Switching Roles**: Click **Sign out** in the top-right operator pill at any time to experience how the Console dynamically scopes navigation, actions, and outbound types to each role's RBAC permissions.

### Key Personas to Try
| Persona | Username | Role & Team | Try This Workflow |
| --- | --- | --- | --- |
| **Platform Admin** | `admin` / `neha.kapoor` | Platform Admin (`PLATFORM_ADMINS`) | Full visibility across all modules, Access Control, and Voice Studios |
| **Support Agent** | `priya.sharma` | Support Agent (`SUPPORT_DESK`) | Search customers in Account 360, raise fee waivers, card blocks, disputes |
| **Operations Approver** | `vikram.nair` | Operations Approver (`OPS_DESK`) | Approve/reject NSTP requests, chargebacks, and back-office postings |
| **Collections Manager / Agent** | `manish.tiwari` / `kavita.joshi` | Collections Ops / Calling Desk | Work 30–59 DPD accounts, log PTPs, run Collections Voice outbound calls |
| **Offers & Growth Manager** | `meera.menon` | Offers & Growth (`GROWTH_OFFERS`) | Generate Personal Loan/EMI/CLI offers & ring customers from Offer Calls |
| **AI & Voice Ops Lead** | `aditya.kulkarni` | Voice AI & QA (`VOICE_AI_OPS`) | Configure Inbound/Outbound agents, review smooth call playback & QA |
| **Product Maker / Checker** | `kiran.desai` / `rajeshwari.bose` | Product Makers / Checkers | Draft a policy as Maker → sign in as Checker to review diff & activate |
| **Compliance Viewer** | `sunil.chatterjee` | Compliance & Audit (`COMPLIANCE_AUDIT`) | Read-only inspection of accounts, policies, and voice sessions |

---

## 3. Five-Minute Guided Walkthrough

### Step 1 — Inspect a Customer in Account 360 (Default Landing Page)
1. Sign in as `admin` or `priya.sharma`. You land directly on **Account 360**.
2. Click any seeded customer (or press **`⌘K`** / **`/`** from anywhere to jump to an account by name, mobile, or `#number`).
3. Inspect live **Credit Limit utilisation**, **Total Outstanding (Billed vs Unbilled)**, **Days Past Due**, **Bills**, **Transactions**, **Cards**, **Loans/EMIs**, and **Offers**.
4. Open **More actions ▾** to test actions like **Fee Waiver**, **Supplementary Card (Extra for Self)**, **Add-On Card (For Family/Relative)**, **EMI Conversion**, or **Card Lock/Block**.

### Step 2 — Test Live Multilingual Inbound Voice Support
1. Open the **Consumer App** (`/app/`) in a second tab and sign in with **`9813344556`** (*Arjun Kapoor — Waiver & Card Servicing Ready*).
2. Tap **Support → Call Support**. The full-screen live voice UI opens.
3. Speak naturally in **English, Hindi, or Punjabi** (you can even switch languages mid-call!).
4. Complete the agent's security question (KBA), then ask:
   - *"Can you waive my late payment fee?"* (Agent checks `list_waivable_transactions` + `check_permissible_policy` live.)
   - *"I want an extra supplementary card for myself"* vs *"I want an add-on card for my wife."* (Both share your existing credit limit; Add-On collects relative details.)
   - *"That's all, thank you, bye."* (Agent delivers a warm farewell and disconnects cleanly from its side.)

### Step 3 — Trigger an Outbound WhatsApp-Style Campaign Call
1. Keep the **Consumer App** (`/app/`) signed in as:
   - **`9816677889`** (*Raghavendra Kulkarni*) for a **Pre-Approved ₹2,50,000 Personal Loan & ₹48,000 EMI Offer**, OR
   - **`9817788990`** (*Nandini Choudhary*) for a **30–59 DPD Collections Calling** case.
2. In the **Operations Console**, go to **Offers** (or **Collections**) and click **📞 Test Call** — or go to **Outbound Agents → Voice Footprint** (`[ Collections | Offers ]`) and click **Ring app** (or **📞 Voice call** to speak directly inside the Console).
3. Watch the Consumer App **ring full-screen like WhatsApp** with chime, **Decline**, and **Accept**. Tap **Accept** to speak live with the outbound Gemini voice specialist!

### Step 4 — Review Call Recordings, Tool Traces & Maker-Checker Approvals
1. Open **Inbound Agents → Voice Sessions** or **Outbound Agents → Voice Sessions** (`[ All Outbound | Collections | Offers ]`).
2. Click the play button for smooth two-track audio playback, or click any row to inspect the full transcript, mood/CSAT, every core tool call executed, and submit a **Human QA** rating.
3. Open **Approvals & Back Office** to approve or reject any NSTP requests logged by agents or voice calls.

### Step 5 — Configure Policies, RBAC & Time-Travel Books
- **Policies**: Configure deterministic fee slabs, interest rates, billing cycles, rewards, and delinquency rules.
- **Inbound Agents → Agent Policies**: Configure RBI-aligned agent support/query/complaint instructions (Disputes & Zero-Liability, Late Fee Waivers, EMI Disclosures, Supplementary vs Add-On Card).
- **Access Control**: Toggle any dashboard group (`Work`, `Configure`, `Inbound Agents`, `Outbound Agents`, `Simulate`), individual module, or granular feature per role.
- **Book Simulator**: Create isolated sandbox books and advance time day-by-day through the real EOD/SOD batch engine.

---

## 4. Console Navigation Map

| Sidebar Group | Modules | Purpose |
| --- | --- | --- |
| **Work** | `Account 360`, `Service Requests`, `Approvals & Back Office`, `Collections`, `Disputes`, `Offers` | Day-to-day customer servicing, NSTP approvals, recovery, disputes, and cross-sell offers |
| **Configure** | `Programs`, `Policies`, `Access Control` | Product definitions, deterministic rules, and RBAC (Roles, Teams, Users) |
| **Inbound Agents** | `Voice Agents`, `Voice Footprint`, `Voice Sessions`, `Agent Policies` | Manage inbound coordinator/specialists, live caller studio, call replay/QA, and agentic rules |
| **Outbound Agents** | `Voice Agents`, `Voice Footprint`, `Voice Sessions`, `Campaigns & Policies` | Unified Collections & Offers outbound studio with `[ Collections \| Offers ]` type switcher |
| **Simulate** | `Book Simulator` | Safe isolated time-travel sandbox using the real EOD/SOD engine |

---

## 5. Ready-to-Test Seeded Customer Numbers (`/app/`)

| Customer | Mobile | Program | Ready-to-Test Scenario |
| --- | --- | --- | --- |
| **Aarav Mehta** | `9810012345` | Sapphiro CC | Healthy prime, pending auth hold, rewards points, linked UPI |
| **Arjun Kapoor** | `9813344556` | Sapphiro CC | 0 DPD, posted fees for waiver, active/blocked/issued cards, EMI eligible |
| **Raghavendra Kulkarni** | `9816677889` | Sapphiro CC | Pre-approved ₹2.5L Personal Loan, ₹48k EMI & ₹3.5L CLI offers (Outbound Offer Calls) |
| **Nandini Choudhary** | `9817788990` | Sapphiro CC | 30–59 DPD overdue account assigned to Collections Calling Desk (Outbound Collections) |
| **Shreya Banerjee** | `9815566778` | Sapphiro CC | Zero-balance closed account ready for NOC / Closure Certificate |

---

## 6. Power-User Keyboard Shortcuts

| Shortcut | Action |
| --- | --- |
| `⌘K` or `/` | Open global Command Palette (search customers, `#IDs`, pages, and actions) |
| `?` | Open Keyboard Shortcuts cheat sheet |
| `[` | Collapse / expand the Obsidian navigation rail |
| `G` then `A` / `R` / `O` / `C` / `D` / `F` / `P` / `V` | Jump directly to Account 360, Requests, Approvals, Collections, Disputes, Offers, Policies, or Voice Agents |
| `Esc` | Close any modal, palette, or dropdown menu |
