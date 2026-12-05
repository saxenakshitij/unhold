# Unhold — Brand & Dashboard Design Guideline

> **Unhold** is the credit management & relationship operations platform built to eliminate operational friction: deterministic ledger facts on one side, auditable customer resolution on the other.

---

## 1. Brand Identity

* **Name:** `Unhold` (product suite: **Unhold Core** for the CMS financial engine; **Unhold Console** for the operations & relationship workspace).
* **Voice & Tone:** Precise, authoritative, calm under load. Never decorative or conversational in operational controls — every button names the exact ledger or workflow transition it triggers.
* **Brand Mark:** A geometric forward-open **U** monogram rendered in `#1B4DFF` (Unhold Cobalt) with a `#10B981` (Signal Emerald) release dot — symbolising an unblocked flow from hold to settlement.
* **Tagline:** *Deterministic Credit Core & Operations Console.*

---

## 2. Color System (Design Tokens)

A **dual-polarity institutional layout**: a deep **Obsidian Slate** navigation rail anchors workspace identity and global controls, while a crisp **Alabaster** canvas maximizes multi-hour readability for dense financial tables.

### Neutrals & Surfaces
| Token | Hex | Role |
|---|---|---|
| `--rail-bg` | `#0B1120` | Left navigation rail & primary brand anchor |
| `--rail-surface` | `#162033` | Active rail items, rail badges, hover states |
| `--rail-border` | `#1E293B` | Subtle dividers inside rail |
| `--rail-ink` | `#F1F5F9` | Primary rail text |
| `--rail-muted` | `#94A3B8` | Rail hints & secondary labels |
| `--canvas` | `#F4F6FA` | Main page ground |
| `--surface` | `#FFFFFF` | Cards, panels, tables, modals |
| `--surface-subtle` | `#F8FAFC` | Table headers, KPI wells, nested sections |
| `--border` | `#E2E8F0` | Default hairlines and card borders |
| `--border-strong` | `#CBD5E1` | Inputs, interactive controls, active dividers |
| `--ink` | `#0F172A` | Primary body & headings |
| `--ink-soft` | `#475569` | Secondary copy, subtitles, metadata |
| `--ink-faint` | `#64748B` | Captions, muted labels, empty hints |

### Brand & Semantic Accents
| Token | Hex | Soft Tint | Role |
|---|---|---|---|
| `--brand` | `#1B4DFF` | `#EEF2FF` | Primary actions, active tabs, STP badges, focus rings |
| `--brand-hover` | `#153ED6` | — | Primary button hover |
| `--emerald` | `#059669` | `#ECFDF5` | Active / Healthy / Paid / Cleared / Verified |
| `--amber` | `#D97706` | `#FFFBEB` | Pending Approval / Temporary Block / Hold / Partial |
| `--crimson` | `#DC2626` | `#FEF2F2` | Permanent Block / NPA / Overdue / Rejected / Irrevocable |
| `--violet` | `#6D28D9` | `#F5F3FF` | Loans / EMI / Simulator / Sandbox context |

---

## 3. Typography

* **UI & Headings (`--sans`):** `'Plus Jakarta Sans', 'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif`
* **Data, IDs & Currency (`--mono`):** `'JetBrains Mono', 'SF Mono', ui-monospace, Menlo, Consolas, monospace`
* **Numeric Discipline:** All currency values (`₹`), DPD counts, rates (`%`), and ledger totals MUST use `font-variant-numeric: tabular-nums;` and right-aligned table columns.

| Element | Size | Weight | Tracking |
|---|---|---|---|
| Page Title (`h1`) | `22px` | `700` | `-0.02em` |
| Section Heading (`h2`) | `15.5px` | `700` | `-0.01em` |
| Eyebrow / Card Label (`h3`) | `11px` | `700` | `+0.08em` uppercase |
| KPI Figure | `22px` | `700` | `-0.02em` tabular mono |
| Body / Table Cell | `13.5px` | `400` | normal |
| Badge / Pill | `11px` | `600` | `+0.04em` uppercase |

---

## 4. Layout, Spacing & Elevation

* **Grid:** Fixed `256px` left rail + fluid main workspace (`max-width: 1380px`, `24px–28px` padding).
* **Sticky Topbar (`60px`):** Global customer search (name, mobile, CIF), active account context chip, live operator switcher (for testing maker-checker separation), and quick ledger verification indicator.
* **Radius:** `8px` cards/panels, `6px` inputs/buttons, `999px` status pills.
* **Elevation:** Flat 1px borders (`--border`) by default; subtle shadow (`0 1px 2px rgba(15,23,42,.04)`) on cards and `0 12px 32px rgba(15,23,42,.14)` on modals/dropdowns.

---

## 5. Component & Interaction Guidelines

1. **Idempotency & Evidence Banner:** Every mutating action automatically attaches a unique `Idempotency-Key` header and surfaces a clickable `operation_id` pill that reads back `GET /api/cms/v1/operations/{id}` (showing posted voucher IDs and exact state).
2. **Maker-Checker Operator Switcher:** Because Unhold enforces maker-checker separation (`actor != created_by`), the topbar includes an operator selector (`crm.agent`, `ops.lead`, `risk.approver`, `collections.mgr`) so reviewers can switch roles transparently.
3. **Status Pill Semantics:**
   * `ok` (Emerald): `ACTIVE`, `PAID`, `RESOLVED`, `COMPLETED`, `APPROVED`, `CURRENT`, `STP`
   * `warn` (Amber): `PENDING_APPROVAL`, `PARTIALLY_PAID`, `TEMPORARY`, `OPEN`, `IN_PROGRESS`, `CONDITIONAL`
   * `danger` (Crimson): `PERMANENT`, `NPA`, `OVERDUE`, `REJECTED`, `FAILED`, `WRITE_OFF`, `PERM_BLOCKED`
   * `brand` (Cobalt): `NSTP`, `QUOTED`, `GENERATED`, `EOD`, `SOD`
   * `muted` (Slate): `CLOSED`, `CANCELLED`, `EXPIRED`, `SUPERSEDED`
4. **Irreversible Action Guardrails:** Permanent block codes, write-offs, and account closures use crimson styling, explicit reason inputs, and clear warnings before submission.
5. **Responsive Density:** KPI strips auto-fit (`minmax(175px, 1fr)`); forms wrap cleanly in 2–3 column grids; tables scroll horizontally on narrow viewports without breaking layout.
