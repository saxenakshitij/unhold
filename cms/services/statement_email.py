"""Unhold Branded HTML & Plain-Text Statement Email Renderer.

Table-based, inline-CSS HTML email styled strictly to the Unhold Brand & Design
Guideline (Obsidian #0B1120, Alabaster #F8FAFC, Unhold Cobalt #1B4DFF, Signal
Emerald #059669), compatible with Gmail, Outlook, and Apple Mail.

Used both for automatic billing-cycle statement runs and customer support
statement retriggers / duplicate statement requests.
"""
from __future__ import annotations

from html import escape
from typing import Iterable

from cms.core.money import fmt


def _inr(paise: int | None) -> str:
    val = int(paise or 0)
    return f"&#8377;{fmt(val)}" if val >= 0 else f"-&#8377;{fmt(-val)}"


def _inr_text(paise: int | None) -> str:
    val = int(paise or 0)
    return f"INR {fmt(val)}" if val >= 0 else f"-INR {fmt(-val)}"


def _human(value: str | None) -> str:
    if not value:
        return "—"
    acronyms = {"EMI", "GST", "UPI", "POS", "ATM", "ECOM", "FX", "LPC", "INR", "TAD", "MAD"}
    parts = str(value).replace("_", " ").split()
    return " ".join(p.upper() if p.upper() in acronyms else p.capitalize() for p in parts)


def render_statement_email_html(
    bill,
    entries: Iterable,
    *,
    account,
    customer,
    program,
    client,
    limits=None,
    trigger: str = "STATEMENT_RUN",
) -> str:
    """Return a complete, self-contained branded HTML email for a statement."""
    stmt_ref = f"#{bill.bill_reference}" if getattr(bill, "bill_reference", None) else f"#{bill.bill_number}"
    client_name = escape(getattr(client, "client_name", None) or "Unhold Partner Bank")
    program_name = escape(getattr(program, "program_name", None) or "Credit Account")
    cust_name = escape(getattr(customer, "customer_full_name", None) or "Valued Customer")
    acct_tail = escape(str(getattr(account, "account_number", "") or "")[-4:] or "XXXX")

    period_start = bill.billing_period_start.strftime("%d %b %Y") if bill.billing_period_start else "—"
    period_end = bill.billing_period_end.strftime("%d %b %Y") if bill.billing_period_end else "—"
    stmt_date = bill.statement_date.strftime("%d %b %Y") if bill.statement_date else "—"
    due_date = bill.payment_due_date.strftime("%d %b %Y") if bill.payment_due_date else "—"

    is_retrigger = str(trigger or "").upper() in ("RESEND", "RETRIGGER", "DUPLICATE", "SERVICE_REQUEST")
    banner_note = (
        "As requested via Customer Support, here is a copy of your account statement."
        if is_retrigger
        else "Your monthly statement is ready. Please review the payment summary and transactions below."
    )
    trigger_pill = "CUSTOMER SUPPORT COPY" if is_retrigger else "MONTHLY STATEMENT"

    # Limit strip
    alloc_limit = getattr(limits, "allocated_limit_paise", None) if limits else None
    avail_limit = getattr(limits, "available_limit_paise", None) if limits else None

    # Breakdown rows
    breakdown_items = [
        ("Retail Principal", getattr(bill, "principal_due_paise", 0) or 0),
        ("Cash Principal", getattr(bill, "cash_principal_due_paise", 0) or 0),
        ("EMI Principal", getattr(bill, "emi_principal_due_paise", 0) or 0),
        ("EMI Interest", getattr(bill, "emi_interest_due_paise", 0) or 0),
        ("Fees", getattr(bill, "fees_due_paise", 0) or 0),
        ("Charges (Late / Finance)", getattr(bill, "charges_due_paise", 0) or 0),
        ("GST / Taxes", getattr(bill, "gst_due_paise", 0) or 0),
    ]
    breakdown_rows = [
        (label, amt) for label, amt in breakdown_items if amt != 0
    ]
    if not breakdown_rows:
        breakdown_rows = [("Statement Balance", bill.total_amount_due_paise or 0)]

    breakdown_html = "".join(
        f"""
        <tr>
          <td style="padding:8px 12px;border-bottom:1px solid #E2E8F0;font-size:13px;color:#334155;">{escape(lbl)}</td>
          <td align="right" style="padding:8px 12px;border-bottom:1px solid #E2E8F0;font-size:13px;font-weight:600;color:#0F172A;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;">{_inr(amt)}</td>
        </tr>"""
        for lbl, amt in breakdown_rows
    )

    # Transaction register (customer-facing entries up to 20)
    ent_list = [
        e for e in (entries or [])
        if getattr(e, "due_amount_paise", 0) != 0
    ][:20]

    if ent_list:
        tx_rows_html = "".join(
            f"""
            <tr>
              <td style="padding:8px 10px;border-bottom:1px solid #E2E8F0;font-size:12px;color:#475569;white-space:nowrap;">
                {e.value_date.strftime("%d %b") if getattr(e, "value_date", None) else "—"}
              </td>
              <td style="padding:8px 10px;border-bottom:1px solid #E2E8F0;font-size:12px;color:#0F172A;">
                <strong>{escape(getattr(e, "merchant_name", None) or getattr(e, "narrative", None) or _human(getattr(e, "transaction_code", "")))}</strong>
                <div style="font-size:11px;color:#64748B;">{escape(_human(getattr(e, "ledger_code", "")))}</div>
              </td>
              <td align="right" style="padding:8px 10px;border-bottom:1px solid #E2E8F0;font-size:12px;font-weight:600;white-space:nowrap;color:{'#059669' if e.due_amount_paise < 0 else '#0F172A'};font-family:ui-monospace,SFMono-Regular,Menlo,monospace;">
                {'CR ' if e.due_amount_paise < 0 else ''}{_inr(abs(e.due_amount_paise))}
              </td>
            </tr>"""
            for e in ent_list
        )
    else:
        tx_rows_html = """
            <tr>
              <td colspan="3" style="padding:14px 12px;font-size:12px;color:#64748B;text-align:center;">
                No new transactions posted in this billing cycle.
              </td>
            </tr>"""

    limits_block = ""
    if alloc_limit is not None:
        limits_block = f"""
        <tr>
          <td style="padding:0 28px 18px 28px;">
            <table width="100%" cellpadding="0" cellspacing="0" role="presentation" style="background:#F8FAFC;border:1px solid #E2E8F0;border-radius:8px;">
              <tr>
                <td width="50%" style="padding:10px 14px;border-right:1px solid #E2E8F0;">
                  <div style="font-size:11px;text-transform:uppercase;letter-spacing:0.05em;color:#64748B;font-weight:600;">Credit Limit</div>
                  <div style="font-size:15px;font-weight:700;color:#0F172A;margin-top:2px;">{_inr(alloc_limit)}</div>
                </td>
                <td width="50%" style="padding:10px 14px;">
                  <div style="font-size:11px;text-transform:uppercase;letter-spacing:0.05em;color:#64748B;font-weight:600;">Available Limit</div>
                  <div style="font-size:15px;font-weight:700;color:#059669;margin-top:2px;">{_inr(avail_limit or 0)}</div>
                </td>
              </tr>
            </table>
          </td>
        </tr>"""

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1" />
  <title>Unhold Statement {escape(stmt_ref)}</title>
</head>
<body style="margin:0;padding:0;background-color:#F4F6FA;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;color:#0F172A;">
  <table width="100%" cellpadding="0" cellspacing="0" role="presentation" style="background-color:#F4F6FA;padding:24px 12px;">
    <tr>
      <td align="center">
        <table width="620" cellpadding="0" cellspacing="0" role="presentation" style="max-width:620px;width:100%;background:#FFFFFF;border-radius:12px;overflow:hidden;border:1px solid #E2E8F0;box-shadow:0 4px 16px rgba(11,17,32,0.06);">

          <!-- Unhold Brand Header -->
          <tr>
            <td style="background:#0B1120;padding:22px 28px;border-bottom:3px solid #1B4DFF;">
              <table width="100%" cellpadding="0" cellspacing="0" role="presentation">
                <tr>
                  <td valign="middle">
                    <div style="font-size:20px;font-weight:800;letter-spacing:0.08em;color:#FFFFFF;">
                      UNHOLD <span style="color:#1B4DFF;">&#9679;</span>
                    </div>
                    <div style="font-size:12px;color:#94A3B8;margin-top:4px;">
                      {client_name} &middot; {program_name}
                    </div>
                  </td>
                  <td align="right" valign="middle">
                    <span style="display:inline-block;background:#162033;color:#93C5FD;border:1px solid #1E3A8A;border-radius:999px;padding:4px 10px;font-size:10px;font-weight:700;letter-spacing:0.06em;">
                      {trigger_pill}
                    </span>
                    <div style="font-size:12px;color:#CBD5E1;margin-top:6px;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;">
                      Statement {escape(stmt_ref)}
                    </div>
                  </td>
                </tr>
              </table>
            </td>
          </tr>

          <!-- Greeting -->
          <tr>
            <td style="padding:24px 28px 16px 28px;">
              <div style="font-size:16px;font-weight:700;color:#0B1120;">Dear {cust_name},</div>
              <p style="margin:8px 0 0 0;font-size:13.5px;line-height:1.55;color:#475569;">
                {banner_note}
              </p>
              <div style="margin-top:10px;font-size:12px;color:#64748B;">
                Account ending <strong style="color:#0F172A;">XXXX {acct_tail}</strong> &middot;
                Billing Period: <strong style="color:#0F172A;">{period_start} – {period_end}</strong> &middot;
                Statement Date: <strong style="color:#0F172A;">{stmt_date}</strong>
              </div>
            </td>
          </tr>

          <!-- Payment Summary KPIs -->
          <tr>
            <td style="padding:0 28px 18px 28px;">
              <table width="100%" cellpadding="0" cellspacing="0" role="presentation" style="background:#EEF2FF;border:1px solid #C7D2FE;border-radius:10px;">
                <tr>
                  <td width="34%" style="padding:14px 14px;border-right:1px solid #C7D2FE;">
                    <div style="font-size:11px;text-transform:uppercase;letter-spacing:0.05em;color:#475569;font-weight:700;">Total Amount Due</div>
                    <div style="font-size:20px;font-weight:800;color:#1B4DFF;margin-top:4px;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;">{_inr(bill.total_amount_due_paise)}</div>
                  </td>
                  <td width="33%" style="padding:14px 14px;border-right:1px solid #C7D2FE;">
                    <div style="font-size:11px;text-transform:uppercase;letter-spacing:0.05em;color:#475569;font-weight:700;">Minimum Due</div>
                    <div style="font-size:17px;font-weight:700;color:#0B1120;margin-top:4px;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;">{_inr(bill.minimum_amount_due_paise)}</div>
                  </td>
                  <td width="33%" style="padding:14px 14px;">
                    <div style="font-size:11px;text-transform:uppercase;letter-spacing:0.05em;color:#475569;font-weight:700;">Payment Due Date</div>
                    <div style="font-size:16px;font-weight:700;color:#0B1120;margin-top:4px;">{due_date}</div>
                  </td>
                </tr>
              </table>
            </td>
          </tr>

          {limits_block}

          <!-- Statement Breakdown -->
          <tr>
            <td style="padding:0 28px 18px 28px;">
              <div style="font-size:12px;font-weight:700;text-transform:uppercase;letter-spacing:0.06em;color:#64748B;margin-bottom:8px;">
                Statement Breakdown
              </div>
              <table width="100%" cellpadding="0" cellspacing="0" role="presentation" style="border:1px solid #E2E8F0;border-radius:8px;overflow:hidden;">
                {breakdown_html}
                <tr style="background:#F8FAFC;">
                  <td style="padding:10px 12px;font-size:13px;font-weight:700;color:#0B1120;">Total Amount Due</td>
                  <td align="right" style="padding:10px 12px;font-size:14px;font-weight:800;color:#1B4DFF;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;">{_inr(bill.total_amount_due_paise)}</td>
                </tr>
              </table>
            </td>
          </tr>

          <!-- Billed Transactions -->
          <tr>
            <td style="padding:0 28px 18px 28px;">
              <div style="font-size:12px;font-weight:700;text-transform:uppercase;letter-spacing:0.06em;color:#64748B;margin-bottom:8px;">
                Transaction Summary
              </div>
              <table width="100%" cellpadding="0" cellspacing="0" role="presentation" style="border:1px solid #E2E8F0;border-radius:8px;overflow:hidden;">
                <thead>
                  <tr style="background:#F8FAFC;">
                    <th align="left" style="padding:8px 10px;border-bottom:1px solid #E2E8F0;font-size:11px;text-transform:uppercase;color:#64748B;">Date</th>
                    <th align="left" style="padding:8px 10px;border-bottom:1px solid #E2E8F0;font-size:11px;text-transform:uppercase;color:#64748B;">Description</th>
                    <th align="right" style="padding:8px 10px;border-bottom:1px solid #E2E8F0;font-size:11px;text-transform:uppercase;color:#64748B;">Amount</th>
                  </tr>
                </thead>
                <tbody>
                  {tx_rows_html}
                </tbody>
              </table>
            </td>
          </tr>

          <!-- Attachment Callout -->
          <tr>
            <td style="padding:0 28px 22px 28px;">
              <div style="background:#F8FAFC;border-left:3px solid #1B4DFF;padding:12px 14px;border-radius:4px;font-size:12.5px;color:#334155;line-height:1.5;">
                <strong>PDF Statement Attached:</strong> Your complete itemised statement is attached to this e-mail as
                <span style="font-family:ui-monospace,SFMono-Regular,Menlo,monospace;color:#0F172A;">statement_{escape(str(bill.bill_number or bill.bill_id))}.pdf</span>.
                Please pay at least the Minimum Amount Due on or before <strong>{due_date}</strong> to avoid late payment charges.
              </div>
            </td>
          </tr>

          <!-- Footer -->
          <tr>
            <td style="background:#0B1120;padding:16px 28px;color:#94A3B8;font-size:11.5px;line-height:1.5;">
              <div>This is an automated communication from <strong style="color:#FFFFFF;">{client_name}</strong> powered by <strong style="color:#FFFFFF;">Unhold</strong>.</div>
              <div style="margin-top:4px;">Need help with a charge, EMI conversion, or statement query? Reach out to Customer Support anytime.</div>
            </td>
          </tr>

        </table>
      </td>
    </tr>
  </table>
</body>
</html>"""


def render_statement_email_text(
    bill,
    *,
    account,
    customer,
    program,
    client,
    trigger: str = "STATEMENT_RUN",
) -> str:
    """Plain-text fallback body for statement emails."""
    stmt_ref = f"#{bill.bill_reference}" if getattr(bill, "bill_reference", None) else f"#{bill.bill_number}"
    cust_name = getattr(customer, "customer_full_name", None) or "Valued Customer"
    program_name = getattr(program, "program_name", None) or "Credit Account"
    client_name = getattr(client, "client_name", None) or "Unhold"
    acct_tail = str(getattr(account, "account_number", "") or "")[-4:] or "XXXX"
    stmt_date = bill.statement_date.strftime("%d %b %Y") if bill.statement_date else "—"
    due_date = bill.payment_due_date.strftime("%d %b %Y") if bill.payment_due_date else "—"
    is_retrigger = str(trigger or "").upper() in ("RESEND", "RETRIGGER", "DUPLICATE", "SERVICE_REQUEST")
    intro = (
        "As requested via Customer Support, please find your statement copy attached."
        if is_retrigger
        else "Your monthly statement has been generated and is attached as a PDF."
    )
    return (
        f"Dear {cust_name},\n\n"
        f"{intro}\n\n"
        f"Program: {program_name} ({client_name})\n"
        f"Account Ending: XXXX {acct_tail}\n"
        f"Statement Reference: {stmt_ref}\n"
        f"Statement Date: {stmt_date}\n"
        f"Total Amount Due: {_inr_text(bill.total_amount_due_paise)}\n"
        f"Minimum Amount Due: {_inr_text(bill.minimum_amount_due_paise)}\n"
        f"Payment Due Date: {due_date}\n\n"
        f"Regards,\n{client_name} · Powered by Unhold\n"
    )
