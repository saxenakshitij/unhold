"""Unhold Statement PDF Generator.

Institutional-grade credit account statement styled strictly to the Unhold
Brand & Design Guideline (Obsidian #0B1120, Alabaster #F8FAFC, Unhold Cobalt
#1B4DFF, Signal Emerald #059669).

Sections:
1. Unhold Brand Header Banner (wordmark, bank/program, statement period, due date)
2. Customer & Account Details (name, father's name, address, mobile, masked OVDs, card)
3. Payment & Outstanding Summary (TAD, MAD, Credit Limit, Open to Buy, breakdown)
4. Transaction Register (Date, Description, Category, Dr/Cr, Amount, Due)
5. Ongoing Loans & EMI Summary (active loans, principal, EMI, outstanding, status)
"""
from __future__ import annotations

from pathlib import Path
from typing import Iterable
from xml.sax.saxutils import escape as xml_escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (Paragraph, SimpleDocTemplate, Spacer, Table,
                                TableStyle)

from cms.core.config import VAR_DIR
from cms.core.money import fmt

STATEMENT_DIR = VAR_DIR / "statements"

# Unhold Design Tokens
OBSIDIAN = colors.HexColor("#0B1120")
OBSIDIAN_SOFT = colors.HexColor("#162033")
COBALT = colors.HexColor("#1B4DFF")
COBALT_TINT = colors.HexColor("#EEF2FF")
EMERALD = colors.HexColor("#059669")
ALABASTER = colors.HexColor("#F8FAFC")
CANVAS = colors.HexColor("#F4F6FA")
BORDER = colors.HexColor("#E2E8F0")
BORDER_STRONG = colors.HexColor("#CBD5E1")
INK = colors.HexColor("#0F172A")
INK_SOFT = colors.HexColor("#475569")
INK_FAINT = colors.HexColor("#64748B")
WHITE = colors.white

_ACRONYMS = {"EMI", "GST", "UPI", "POS", "ATM", "ECOM", "FX", "LPC", "PAN", "INR", "TAD", "MAD", "OTB"}


def _human(value: str | None) -> str:
    if not value:
        return "—"
    parts = str(value).replace("_", " ").split()
    return " ".join(p.upper() if p.upper() in _ACRONYMS else p.capitalize() for p in parts)


def _money(paise: int | None) -> str:
    return f"INR {fmt(paise or 0)}"


def _signed_due(paise: int) -> str:
    return f"INR {fmt(paise)}" if paise >= 0 else f"-INR {fmt(-paise)}"


def _fmt_address(addresses: Iterable | None) -> str:
    if not addresses:
        return "—"
    addr_list = list(addresses)
    perm = next((a for a in addr_list if getattr(a, "customer_address_type", "") == "PERMANENT"), addr_list[0])
    parts = [
        getattr(perm, "customer_address_line1", None),
        getattr(perm, "customer_address_line2", None),
        getattr(perm, "customer_address_city", None),
        getattr(perm, "customer_address_state", None),
        getattr(perm, "customer_address_pincode", None),
    ]
    return ", ".join(str(p) for p in parts if p)


def _fmt_ovds(ovds: Iterable | None) -> str:
    if not ovds:
        return "—"
    items = [
        f"{_human(getattr(o, 'customer_ovd_id_type', ''))}: {getattr(o, 'customer_ovd_id_number_masked', '')}"
        for o in ovds
    ]
    return " · ".join(items) if items else "—"


def build(bill, entries, *, account, customer, program, client,
          addresses=None, ovds=None, limits=None, cards=None, loans=None) -> Path:
    STATEMENT_DIR.mkdir(parents=True, exist_ok=True)
    path = STATEMENT_DIR / f"{bill.bill_id}.pdf"

    doc = SimpleDocTemplate(
        str(path), pagesize=A4,
        leftMargin=15 * mm, rightMargin=15 * mm,
        topMargin=14 * mm, bottomMargin=14 * mm,
        title=f"Unhold Statement #{bill.bill_reference or bill.bill_number}",
        author=f"Unhold · {client.client_name}")

    styles = getSampleStyleSheet()
    brand_title = ParagraphStyle("brand_title", parent=styles["Normal"],
                                 fontName="Helvetica-Bold", fontSize=18,
                                 textColor=WHITE, leading=21)
    brand_sub = ParagraphStyle("brand_sub", parent=styles["Normal"],
                               fontName="Helvetica", fontSize=8.5,
                               textColor=colors.HexColor("#94A3B8"), leading=11)
    brand_right = ParagraphStyle("brand_right", parent=brand_sub, alignment=2,
                                 textColor=WHITE, fontName="Helvetica-Bold", fontSize=9.5)
    brand_right_sub = ParagraphStyle("brand_right_sub", parent=brand_sub, alignment=2)

    sec_head = ParagraphStyle("sec_head", parent=styles["Normal"],
                              fontName="Helvetica-Bold", fontSize=9.5,
                              textColor=OBSIDIAN, spaceBefore=6, spaceAfter=4)
    label_s = ParagraphStyle("label_s", parent=styles["Normal"],
                             fontName="Helvetica-Bold", fontSize=7,
                             textColor=INK_FAINT, leading=9)
    val_s = ParagraphStyle("val_s", parent=styles["Normal"],
                           fontName="Helvetica", fontSize=8,
                           textColor=INK, leading=10.2)
    val_bold = ParagraphStyle("val_bold", parent=val_s, fontName="Helvetica-Bold")
    right_s = ParagraphStyle("right_s", parent=val_s, alignment=2)
    right_bold = ParagraphStyle("right_bold", parent=right_s, fontName="Helvetica-Bold")
    kpi_label = ParagraphStyle("kpi_label", parent=label_s, fontSize=6.8, textColor=INK_SOFT)
    kpi_val = ParagraphStyle("kpi_val", parent=styles["Normal"],
                             fontName="Helvetica-Bold", fontSize=11,
                             textColor=OBSIDIAN, leading=14)
    kpi_val_brand = ParagraphStyle("kpi_val_brand", parent=kpi_val, textColor=COBALT)
    small_s = ParagraphStyle("small_s", parent=styles["Normal"],
                             fontSize=7.2, textColor=INK_FAINT, leading=9.5)

    story = []
    180 * mm

    # 1. Unhold Brand Header Banner
    stmt_ref = f"#{bill.bill_reference}" if getattr(bill, "bill_reference", None) else f"#{bill.bill_number}"
    banner = Table([
        [
            Paragraph("UNHOLD <font color='#1B4DFF'>&#9679;</font>", brand_title),
            Paragraph(f"STATEMENT OF ACCOUNT {xml_escape(stmt_ref)}", brand_right),
        ],
        [
            Paragraph(f"{xml_escape(client.client_name or '')} · {xml_escape(program.program_name or '')}", brand_sub),
            Paragraph(
                f"Period: {bill.billing_period_start.isoformat()} to {bill.billing_period_end.isoformat()} · "
                f"Statement Date: {bill.statement_date.isoformat()}",
                brand_right_sub,
            ),
        ],
    ], colWidths=[95 * mm, 85 * mm])
    banner.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), OBSIDIAN),
        ("LINEBELOW", (0, -1), (-1, -1), 2.2, COBALT),
        ("LEFTPADDING", (0, 0), (-1, -1), 10),
        ("RIGHTPADDING", (0, 0), (-1, -1), 10),
        ("TOPPADDING", (0, 0), (-1, 0), 10),
        ("BOTTOMPADDING", (0, 0), (-1, 0), 2),
        ("TOPPADDING", (0, 1), (-1, 1), 1),
        ("BOTTOMPADDING", (0, 1), (-1, 1), 9),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]))
    story += [banner, Spacer(1, 8)]

    # 2. Customer & Account Details Box
    acct_alias = f"#{account.account_number}" if getattr(account, "account_number", None) else account.account_id
    card_str = "—"
    if cards:
        primary = list(cards)[0]
        card_str = f"{getattr(primary, 'network', '')} •••• {getattr(primary, 'card_last_four', 'XXXX')}"

    father_name = getattr(customer, "customer_father_name", None) or "—"
    dob_str = customer.customer_dob.isoformat() if getattr(customer, "customer_dob", None) else "—"
    addr_str = _fmt_address(addresses)
    ovd_str = _fmt_ovds(ovds)

    cust_table = Table([
        [Paragraph("CUSTOMER NAME", label_s), Paragraph(xml_escape(customer.customer_full_name or "—"), val_bold),
         Paragraph("ACCOUNT NUMBER", label_s), Paragraph(xml_escape(acct_alias), val_bold)],
        [Paragraph("FATHER'S NAME", label_s), Paragraph(xml_escape(father_name), val_s),
         Paragraph("PROGRAM", label_s), Paragraph(xml_escape(program.program_name or "—"), val_s)],
        [Paragraph("MOBILE / EMAIL", label_s),
         Paragraph(xml_escape(f"{customer.customer_mobile_number or '—'} · {customer.customer_email_id or '—'}"), val_s),
         Paragraph("CUSTOMER CIF", label_s), Paragraph(xml_escape(customer.customer_cif or "—"), val_s)],
        [Paragraph("DATE OF BIRTH", label_s), Paragraph(xml_escape(dob_str), val_s),
         Paragraph("PRIMARY CARD", label_s), Paragraph(xml_escape(card_str), val_s)],
        [Paragraph("PERMANENT ADDRESS", label_s), Paragraph(xml_escape(addr_str), val_s),
         Paragraph("OVD (MASKED)", label_s), Paragraph(xml_escape(ovd_str), val_s)],
    ], colWidths=[30 * mm, 64 * mm, 28 * mm, 58 * mm])
    cust_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), ALABASTER),
        ("BOX", (0, 0), (-1, -1), 0.75, BORDER),
        ("LINEBELOW", (0, 0), (-1, -2), 0.35, BORDER),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 7),
        ("RIGHTPADDING", (0, 0), (-1, -1), 7),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    story += [cust_table, Spacer(1, 8)]

    # 3. Outstanding & Payment KPI Strip
    total_limit = getattr(limits, "account_allocated_limit", 0) if limits else 0
    otb = getattr(limits, "open_to_buy", 0) if limits else 0
    unpaid = max(0, bill.total_amount_due_paise - bill.amount_paid_paise)

    kpi_strip = Table([
        [
            Paragraph("TOTAL AMOUNT DUE (TAD)", kpi_label),
            Paragraph("MINIMUM AMOUNT DUE (MAD)", kpi_label),
            Paragraph("PAYMENT DUE DATE", kpi_label),
            Paragraph("CREDIT LIMIT / OPEN TO BUY", kpi_label),
        ],
        [
            Paragraph(_money(bill.total_amount_due_paise), kpi_val_brand),
            Paragraph(_money(bill.minimum_amount_due_paise), kpi_val),
            Paragraph(bill.payment_due_date.isoformat(), kpi_val),
            Paragraph(f"{_money(otb)}" if limits else "—", kpi_val),
        ],
        [
            Paragraph(f"Unpaid: {_money(unpaid)}", small_s),
            Paragraph(f"Paid: {_money(bill.amount_paid_paise)}", small_s),
            Paragraph(f"Status: {_human(bill.bill_status)}", small_s),
            Paragraph(f"Total Limit: {_money(total_limit)}" if limits else "", small_s),
        ],
    ], colWidths=[45 * mm, 45 * mm, 42 * mm, 48 * mm])
    kpi_strip.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (0, -1), COBALT_TINT),
        ("BACKGROUND", (1, 0), (-1, -1), WHITE),
        ("BOX", (0, 0), (-1, -1), 0.75, BORDER_STRONG),
        ("LINEBEFORE", (1, 0), (-1, -1), 0.5, BORDER),
        ("LEFTPADDING", (0, 0), (-1, -1), 7),
        ("RIGHTPADDING", (0, 0), (-1, -1), 7),
        ("TOPPADDING", (0, 0), (-1, 0), 6),
        ("BOTTOMPADDING", (0, -1), (-1, -1), 6),
        ("TOPPADDING", (0, 1), (-1, 1), 2),
        ("BOTTOMPADDING", (0, 1), (-1, 1), 1),
    ]))
    story += [kpi_strip, Spacer(1, 8)]

    # Balance Breakdown Table
    story.append(Paragraph("OUTSTANDING SUMMARY", sec_head))
    summary_rows = [
        ["Previous Balance", _money(bill.previous_balance_paise),
         "Purchases & Principal", _money(bill.principal_paise)],
        ["EMI Principal Billed", _money(bill.emi_principal_paise),
         "Fees & Charges", _money(bill.fees_paise)],
        ["Interest Charges", _money(bill.interest_paise),
         "GST (CGST / SGST / IGST)", _money(bill.taxes_paise)],
        ["Payments & Credits", f"-{_money(bill.payments_credits_paise)}",
         "Closing Total Amount Due", _money(bill.total_amount_due_paise)],
    ]
    summary_tbl = Table([
        [Paragraph(a, val_s), Paragraph(f"<b>{b}</b>", right_s),
         Paragraph(c, val_s), Paragraph(f"<b>{d}</b>", right_bold)]
        for a, b, c, d in summary_rows
    ], colWidths=[46 * mm, 44 * mm, 48 * mm, 42 * mm])
    summary_tbl.setStyle(TableStyle([
        ("BOX", (0, 0), (-1, -1), 0.6, BORDER),
        ("LINEBELOW", (0, 0), (-1, -2), 0.35, BORDER),
        ("LINEBEFORE", (2, 0), (2, -1), 0.5, BORDER),
        ("BACKGROUND", (2, 3), (3, 3), COBALT_TINT),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    story += [summary_tbl, Spacer(1, 10)]

    # 4. Transaction List
    story.append(Paragraph("TRANSACTION DETAILS", sec_head))
    th_style = ParagraphStyle("th", parent=label_s, textColor=WHITE, fontSize=7.2)
    th_right = ParagraphStyle("th_r", parent=th_style, alignment=2)
    tx_rows = [[
        Paragraph("DATE", th_style),
        Paragraph("CATEGORY", th_style),
        Paragraph("DESCRIPTION", th_style),
        Paragraph("DR / CR", th_style),
        Paragraph("AMOUNT", th_right),
        Paragraph("DUE IMPACT", th_right),
    ]]
    for entry in entries:
        is_debit = entry.entry_direction == "D"
        tx_rows.append([
            Paragraph(entry.transaction_date.isoformat(), val_s),
            Paragraph(xml_escape(_human(entry.transaction_type or entry.transaction_code)), val_s),
            Paragraph(xml_escape((entry.narrative or _human(entry.transaction_code))[:52]), val_s),
            Paragraph("Debit" if is_debit else "Credit", val_s),
            Paragraph(_money(entry.transaction_amount_paise), right_s),
            Paragraph(_signed_due(entry.due_amount_paise), right_bold),
        ])
    cycle_due = sum(e.due_amount_paise for e in entries)
    tx_rows.append([
        "", "", Paragraph("<b>Total Net Transactions This Cycle</b>", val_bold), "", "",
        Paragraph(f"<b>{_signed_due(cycle_due)}</b>", right_bold),
    ])

    tx_table = Table(tx_rows, colWidths=[22 * mm, 30 * mm, 58 * mm, 16 * mm, 27 * mm, 27 * mm], repeatRows=1)
    tx_style = [
        ("BACKGROUND", (0, 0), (-1, 0), OBSIDIAN_SOFT),
        ("LINEBELOW", (0, 0), (-1, 0), 1.0, COBALT),
        ("LINEBELOW", (0, 1), (-1, -2), 0.3, BORDER),
        ("LINEABOVE", (0, -1), (-1, -1), 0.8, OBSIDIAN),
        ("BACKGROUND", (0, -1), (-1, -1), ALABASTER),
        ("BOX", (0, 0), (-1, -1), 0.6, BORDER),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 5),
        ("RIGHTPADDING", (0, 0), (-1, -1), 5),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]
    for i in range(1, len(tx_rows) - 1):
        if i % 2 == 0:
            tx_style.append(("BACKGROUND", (0, i), (-1, i), ALABASTER))
    tx_table.setStyle(TableStyle(tx_style))
    story += [tx_table, Spacer(1, 10)]

    # 5. Ongoing Loans / EMI Summary
    story.append(Paragraph("ONGOING LOANS &amp; EMI PLANS", sec_head))
    active_loans = [
        l for l in (loans or [])
        if getattr(l, "loan_status", "") in ("ACTIVE", "OPEN", "DISBURSED")
    ]
    if active_loans:
        loan_rows = [[
            Paragraph("LOAN ID", th_style),
            Paragraph("TYPE", th_style),
            Paragraph("PRINCIPAL", th_right),
            Paragraph("MONTHLY EMI", th_right),
            Paragraph("OUTSTANDING", th_right),
            Paragraph("TENURE / APR", th_right),
            Paragraph("STATUS", th_style),
        ]]
        for l in active_loans:
            lnum = f"#{l.loan_number}" if getattr(l, "loan_number", None) else l.loan_id[:10]
            apr_pct = f"{(getattr(l, 'roi_bp', 0) or 0) / 100:.2f}%"
            tenure = f"{getattr(l, 'tenure_months', 0)}m · {apr_pct}"
            loan_rows.append([
                Paragraph(xml_escape(lnum), val_bold),
                Paragraph(xml_escape(_human(getattr(l, "loan_type", ""))), val_s),
                Paragraph(_money(getattr(l, "principal_paise", 0)), right_s),
                Paragraph(_money(getattr(l, "emi_amount_paise", 0)), right_s),
                Paragraph(_money(getattr(l, "outstanding_principal_paise", 0)), right_bold),
                Paragraph(xml_escape(tenure), right_s),
                Paragraph(xml_escape(_human(getattr(l, "loan_status", ""))), val_s),
            ])
        loan_tbl = Table(loan_rows, colWidths=[22 * mm, 32 * mm, 26 * mm, 26 * mm, 28 * mm, 26 * mm, 20 * mm], repeatRows=1)
        loan_tbl.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), OBSIDIAN_SOFT),
            ("LINEBELOW", (0, 0), (-1, 0), 1.0, COBALT),
            ("LINEBELOW", (0, 1), (-1, -1), 0.3, BORDER),
            ("BOX", (0, 0), (-1, -1), 0.6, BORDER),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 5),
            ("RIGHTPADDING", (0, 0), (-1, -1), 5),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ]))
        story += [loan_tbl, Spacer(1, 10)]
    else:
        story += [Paragraph("No active loans or EMI plans on this account.", small_s), Spacer(1, 10)]

    # Footer
    story.append(Paragraph(
        f"Unhold Core · {xml_escape(client.client_name or '')} · Deterministic statement generated directly from the "
        f"double-entry ledger for billing cycle {xml_escape(bill.billing_cycle_id or '')}. "
        f"All amounts are in {xml_escape(account.currency)}. Please pay at least the Minimum Amount Due on or before "
        f"{bill.payment_due_date.isoformat()} to avoid late payment charges.",
        small_s,
    ))

    doc.build(story)
    return path
