"""Customer communications: branded HTML statement e-mail delivery & SMTP transport.

Every generated statement triggers `email_statement(...)` with a branded Unhold
HTML email + plain-text fallback + attached PDF statement. Customer Support
retriggers (`STATEMENT_RETRIGGER`, `DUPLICATE_STATEMENT`, and `POST /bills/{id}/email`)
use the exact same pipeline.

SMTP configuration (optional — falls back to preview/synthetic mode when unset):
- SMTP_HOST             e.g. smtp.gmail.com, smtp.resend.com, smtp.sendgrid.net
- SMTP_PORT             default 587 (465 uses implicit SSL, 587 uses STARTTLS)
- SMTP_USERNAME         SMTP login username
- SMTP_PASSWORD         SMTP password / app password / API key
- SMTP_FROM_EMAIL       Sender address (defaults to SMTP_USERNAME or statements@unhold.in)
- SMTP_FROM_NAME        Sender display name (default "Unhold Statements")
- SMTP_USE_TLS          "true" (default) or "false"
- SMTP_OVERRIDE_TO      Optional: redirect all outgoing real emails to this address
                        (useful when testing with synthetic customer emails)
- SMTP_SEND_ON_SIMULATION  "false" (default) — keep bulk simulator runs from spamming
                           real inboxes; explicit resends/retriggers always send when
                           SMTP_HOST is configured.
"""
from __future__ import annotations

import hashlib
import logging
import os
import smtplib
from datetime import datetime, timedelta, timezone
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formataddr
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from cms.core.config import VAR_DIR
from cms.core.errors import NotFound
from cms.core.ids import new
from cms.models import (Account, AccountLimits, Bill, Client, CommunicationLog,
                        Customer, LedgerEntry, Program)
from cms.services.lookups import account_numbers
from cms.services.statement_email import (render_statement_email_html,
                                          render_statement_email_text)

logger = logging.getLogger(__name__)
EMAIL_PREVIEW_DIR = VAR_DIR / "statements" / "emails"


def _utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _truthy_env(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def smtp_status() -> dict[str, Any]:
    host = (os.getenv("SMTP_HOST") or "").strip()
    port = int(os.getenv("SMTP_PORT") or "587")
    username = (os.getenv("SMTP_USERNAME") or "").strip()
    from_email = (os.getenv("SMTP_FROM_EMAIL") or username or "statements@unhold.in").strip()
    from_name = (os.getenv("SMTP_FROM_NAME") or "Unhold Statements").strip()
    override_to = (os.getenv("SMTP_OVERRIDE_TO") or "").strip() or None
    return {
        "configured": bool(host),
        "host": host or None,
        "port": port,
        "from_email": from_email,
        "from_name": from_name,
        "use_tls": _truthy_env("SMTP_USE_TLS", default=True),
        "override_to": override_to,
        "send_on_simulation": _truthy_env("SMTP_SEND_ON_SIMULATION", default=False),
    }


def _send_via_smtp(
    *,
    to_email: str,
    subject: str,
    html_body: str,
    text_body: str,
    pdf_path: Path | None = None,
    attachment_name: str | None = None,
) -> None:
    cfg = smtp_status()
    host = cfg["host"]
    if not host:
        raise RuntimeError("SMTP_HOST is not configured")
    port = cfg["port"]
    username = (os.getenv("SMTP_USERNAME") or "").strip()
    password = (os.getenv("SMTP_PASSWORD") or "").strip()
    from_email = cfg["from_email"]
    from_name = cfg["from_name"]

    msg = MIMEMultipart("mixed")
    msg["Subject"] = subject
    msg["From"] = formataddr((from_name, from_email))
    msg["To"] = to_email

    alt = MIMEMultipart("alternative")
    alt.attach(MIMEText(text_body, "plain", "utf-8"))
    alt.attach(MIMEText(html_body, "html", "utf-8"))
    msg.attach(alt)

    if pdf_path and pdf_path.exists():
        part = MIMEApplication(pdf_path.read_bytes(), _subtype="pdf")
        part.add_header(
            "Content-Disposition",
            "attachment",
            filename=attachment_name or pdf_path.name,
        )
        msg.attach(part)

    timeout = int(os.getenv("SMTP_TIMEOUT_SECONDS") or "15")
    if port == 465:
        with smtplib.SMTP_SSL(host, port, timeout=timeout) as server:
            if username and password:
                server.login(username, password)
            server.sendmail(from_email, [to_email], msg.as_string())
    else:
        with smtplib.SMTP(host, port, timeout=timeout) as server:
            server.ehlo()
            if cfg["use_tls"]:
                server.starttls()
                server.ehlo()
            if username and password:
                server.login(username, password)
            server.sendmail(from_email, [to_email], msg.as_string())


class CommunicationService:
    def __init__(self, session: Session):
        self.session = session

    def _bill_context(self, bill: Bill) -> dict[str, Any]:
        account = self.session.get(Account, bill.account_id)
        if not account:
            raise NotFound("account not found", details={"account_id": bill.account_id})
        customer = self.session.get(Customer, account.customer_id)
        program = self.session.get(Program, account.program_id)
        client = self.session.get(Client, account.client_id) if account.client_id else None
        limits = self.session.scalar(
            select(AccountLimits).where(AccountLimits.account_id == account.account_id)
        )
        entries = list(self.session.scalars(
            select(LedgerEntry)
            .where(LedgerEntry.bill_id == bill.bill_id)
            .order_by(LedgerEntry.value_date.asc(), LedgerEntry.created_at.asc())
        ))
        return {
            "account": account,
            "customer": customer,
            "program": program,
            "client": client,
            "limits": limits,
            "entries": entries,
        }

    def render_bill_email_html(self, bill_id: str, *, trigger: str = "STATEMENT_RUN") -> str:
        bill = self.session.get(Bill, bill_id)
        if not bill:
            raise NotFound("bill not found", details={"bill_id": bill_id})
        ctx = self._bill_context(bill)
        return render_statement_email_html(
            bill,
            ctx["entries"],
            account=ctx["account"],
            customer=ctx["customer"],
            program=ctx["program"],
            client=ctx["client"],
            limits=ctx["limits"],
            trigger=trigger,
        )

    def preview_html(self, communication_id: str) -> str:
        comm = self.session.get(CommunicationLog, communication_id)
        if not comm:
            raise NotFound("communication not found", details={"communication_id": communication_id})
        saved = EMAIL_PREVIEW_DIR / f"{comm.communication_id}.html"
        if saved.exists():
            return saved.read_text(encoding="utf-8")
        if comm.bill_id:
            return self.render_bill_email_html(comm.bill_id, trigger=comm.trigger or "STATEMENT_RUN")
        raise NotFound("no HTML preview available for this communication")

    def email_statement(
        self,
        bill: Bill,
        *,
        trigger: str = "STATEMENT_RUN",
        actor: str = "system",
        recipient_email: str | None = None,
    ) -> CommunicationLog:
        ctx = self._bill_context(bill)
        account = ctx["account"]
        customer = ctx["customer"]
        program = ctx["program"]
        client = ctx["client"]

        now = datetime.now(timezone.utc)
        registered_email = (customer.customer_email_id if customer else None) or ""
        effective_recipient = (recipient_email or "").strip() or registered_email
        statement_date = bill.statement_date.strftime("%d %b %Y") if bill.statement_date else ""
        acct_tail = str(account.account_number or "")[-4:]
        is_retrigger = str(trigger or "").upper() in ("RESEND", "RETRIGGER", "DUPLICATE", "SERVICE_REQUEST")
        subject_prefix = "[Copy] " if is_retrigger else ""
        subject = (
            f"{subject_prefix}Your {program.program_name if program else 'card'} statement "
            f"for {statement_date} · account ending {acct_tail}"
        )
        attachment_name = f"statement_{bill.bill_number or bill.bill_id}.pdf"

        comm_id = new("communication")
        html_body = render_statement_email_html(
            bill,
            ctx["entries"],
            account=account,
            customer=customer,
            program=program,
            client=client,
            limits=ctx["limits"],
            trigger=trigger,
        )
        text_body = render_statement_email_text(
            bill,
            account=account,
            customer=customer,
            program=program,
            client=client,
            trigger=trigger,
        )

        # Persist branded HTML preview on disk for Console inspection
        try:
            EMAIL_PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
            (EMAIL_PREVIEW_DIR / f"{comm_id}.html").write_text(html_body, encoding="utf-8")
        except Exception as exc:
            logger.debug("could not cache statement email html: %s", exc)

        log = CommunicationLog(
            communication_id=comm_id,
            account_id=account.account_id,
            customer_id=account.customer_id,
            bill_id=bill.bill_id,
            channel="EMAIL",
            template="STATEMENT_HTML_V1",
            recipient=effective_recipient or "(no e-mail on file)",
            subject=subject,
            attachment=attachment_name,
            trigger=trigger,
            triggered_by=actor,
        )

        cfg = smtp_status()
        target_email = (recipient_email or "").strip() or cfg["override_to"] or registered_email
        is_sim_actor = (actor or "").lower() in ("simulator", "seed")
        should_send_real = bool(
            cfg["configured"]
            and target_email
            and (is_retrigger or not is_sim_actor or cfg["send_on_simulation"])
        )

        if not effective_recipient and not target_email:
            log.delivery_status = "BOUNCED"
            log.failure_reason = "No e-mail address on file for the customer"
        elif should_send_real:
            pdf_path = Path(bill.statement_pdf_path) if bill.statement_pdf_path else None
            try:
                _send_via_smtp(
                    to_email=target_email,
                    subject=subject,
                    html_body=html_body,
                    text_body=text_body,
                    pdf_path=pdf_path,
                    attachment_name=attachment_name,
                )
                log.sent_at = now
                log.delivered_at = datetime.now(timezone.utc)
                log.delivery_status = "DELIVERED"
                if cfg["override_to"] and not recipient_email:
                    log.recipient = f"{effective_recipient} (routed → {cfg['override_to']})"
            except Exception as exc:
                logger.warning("SMTP statement delivery failed for %s: %s", bill.bill_id, exc)
                log.delivery_status = "BOUNCED"
                log.failure_reason = f"SMTP delivery failed: {type(exc).__name__}: {exc}"[:240]
        else:
            # Deterministic synthetic gateway outcome when SMTP_HOST is not configured
            # or during bulk simulator runs (SMTP_SEND_ON_SIMULATION=false).
            log.sent_at = now
            log.delivered_at = now + timedelta(seconds=4)
            digest = int(hashlib.sha1(f"{bill.bill_id}:{trigger}".encode()).hexdigest(), 16)
            log.delivery_status = "OPENED" if digest % 3 == 0 else "DELIVERED"

        self.session.add(log)
        self.session.flush()
        return log

    def resend(
        self,
        bill_id: str,
        *,
        actor: str,
        trigger: str = "RESEND",
        recipient_email: str | None = None,
    ) -> CommunicationLog:
        bill = self.session.get(Bill, bill_id)
        if not bill:
            raise NotFound("bill not found", details={"bill_id": bill_id})
        return self.email_statement(
            bill, trigger=trigger, actor=actor, recipient_email=recipient_email
        )

    def to_dict(self, c: CommunicationLog, *, numbers: dict[str, Any] | None = None) -> dict[str, Any]:
        numbers = numbers or {}
        return {
            "communication_id": c.communication_id,
            "account_id": c.account_id,
            "account_number": numbers.get(c.account_id),
            "customer_id": c.customer_id,
            "bill_id": c.bill_id,
            "channel": c.channel,
            "template": c.template,
            "recipient": c.recipient,
            "subject": c.subject,
            "attachment": c.attachment,
            "statement_pdf_url": f"/api/cms/v1/bills/{c.bill_id}/statement.pdf" if c.bill_id else None,
            "email_preview_url": f"/api/cms/v1/communications/{c.communication_id}/preview",
            "delivery_status": c.delivery_status,
            "trigger": c.trigger,
            "triggered_by": c.triggered_by,
            "sent_at": _utc(c.sent_at).isoformat() if c.sent_at else None,
            "delivered_at": _utc(c.delivered_at).isoformat() if c.delivered_at else None,
            "failure_reason": c.failure_reason,
            "created_at": _utc(c.created_at).isoformat(),
        }

    def list(
        self,
        *,
        account_id: str | None = None,
        status: str | None = None,
        q: str | None = None,
        limit: int = 300,
    ) -> list[dict[str, Any]]:
        stmt = select(CommunicationLog)
        if account_id:
            stmt = stmt.where(CommunicationLog.account_id == account_id)
        if status:
            stmt = stmt.where(CommunicationLog.delivery_status == status)
        rows = list(self.session.scalars(
            stmt.order_by(CommunicationLog.created_at.desc()).limit(limit)
        ))
        numbers = account_numbers(self.session, (r.account_id for r in rows))
        items = [self.to_dict(r, numbers=numbers) for r in rows]
        if q:
            needle = q.lower()
            items = [
                i for i in items
                if needle in " ".join(
                    str(i.get(k) or "")
                    for k in ("recipient", "subject", "account_number", "delivery_status", "attachment")
                ).lower()
            ]
        return items
