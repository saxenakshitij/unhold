"""Queries: answer, then log.

Every query the customer asks is answered from authoritative data and registered
as a service request with category QUERY, the catalogue type, the owning team and
the answer payload. "Answer a question" is therefore always traceable, and the
query catalogue doubles as the reporting taxonomy.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from cms.core.errors import NotFound, ValidationFailed
from cms.core.ids import new
from cms.domain import catalogue
from cms.models import Account, Bill, Card, LedgerEntry, ServiceRequest
from cms.services.billing import BillingService
from cms.services.delinquency import DelinquencyService
from cms.services.fees import FeeService
from cms.services.ledger import LedgerService
from cms.services.limits import LimitsService
from cms.services.loans import LoanService


_CONSENT_LABELS = {
    "MITC": "Most important terms and conditions",
    "TNC": "Terms and conditions",
    "KYC": "KYC verification",
    "CKYC": "Central KYC record lookup",
    "VKYC": "Video KYC",
    "BUREAU_PULL": "Credit bureau check",
    "E_MANDATE": "Auto-debit mandate",
    "NACH": "Auto-debit mandate",
    "MARKETING": "Marketing messages",
    "WHATSAPP": "WhatsApp messages",
    "DATA_SHARING": "Sharing data with partners",
}


class QueryService:
    def __init__(self, session: Session):
        self.session = session
        self.ledger = LedgerService(session)
        self.billing = BillingService(session)
        self.limits = LimitsService(session)
        self.loans = LoanService(session)
        self.fees = FeeService(session)
        self.delinquency = DelinquencyService(session)
        self.handlers = {
            "OUTSTANDING_BALANCE": self._outstanding_balance,
            "BILLED_OUTSTANDING": self._billed_outstanding,
            "UNBILLED_OUTSTANDING": self._unbilled_outstanding,
            "TOTAL_AMOUNT_DUE": self._total_amount_due,
            "MINIMUM_DUE": self._minimum_due,
            "PAYMENT_DUE_DATE": self._payment_due_date,
            "AVAILABLE_LIMIT": self._available_limit,
            "CASH_LIMIT": self._cash_limit,
            "LAST_PAYMENT": self._last_payment,
            "TRANSACTION_DETAILS": self._transaction_details,
            "STATEMENT_DETAILS": self._statement_details,
            "EMI_SCHEDULE": self._emi_schedule,
            "LOAN_OUTSTANDING": self._loan_outstanding,
            "LOAN_ELIGIBILITY": self._loan_eligibility,
            "CARD_STATUS": self._card_status,
            "DELINQUENCY_STATUS": self._delinquency_status,
            "FEE_EXPLANATION": self._fee_explanation,
            "TICKET_STATUS": self._ticket_status,
            "SURPLUS_BALANCE": self._surplus_balance,
            "BILLING_CYCLE_INFO": self._billing_cycle_info,
            "BLOCK_CODE_STATUS": self._block_code_status,
            "CHANNEL_CONTROLS_STATUS": self._channel_controls_status,
            "RECENT_TRANSACTIONS": self._recent_transactions,
            "REPAYMENT_APPORTIONMENT": self._repayment_apportionment,
            "DISPUTE_STATUS": self._dispute_status,
            "WAIVER_HISTORY": self._waiver_history,
            "ACCOUNT_CLOSURE_READINESS": self._account_closure_readiness,
            "LOAN_QUOTE": self._loan_quote,
            "LAST_BILLED_AMOUNT": self._last_billed_amount,
            "BILL_HISTORY": self._bill_history,
            "UNBILLED_TRANSACTIONS": self._unbilled_transactions,
            "PENDING_AUTHORISATIONS": self._pending_authorisations,
            "REWARDS_BALANCE": self._rewards_balance,
            "REWARDS_HISTORY": self._rewards_history,
            "INTEREST_AND_APR_DETAILS": self._interest_and_apr_details,
            "FEE_SCHEDULE": self._fee_schedule,
            "LOAN_FORECLOSURE_QUOTE": self._loan_foreclosure_quote,
            "CARD_LIST_AND_DETAILS": self._card_list_and_details,
            "UPI_HANDLE_STATUS": self._upi_handle_status,
            "LIMIT_UTILISATION_BREAKDOWN": self._limit_utilisation_breakdown,
            "REPAYMENT_HISTORY": self._repayment_history,
            "COMMUNICATION_HISTORY": self._communication_history,
            "PROFILE_AND_KYC_DETAILS": self._profile_and_kyc_details,
            "PROGRAM_FEATURES_AND_BENEFITS": self._program_features_and_benefits,
            "NEXT_STATEMENT_DATE": self._next_statement_date,
            "PRE_APPROVED_OFFERS": self._pre_approved_offers,
            "CALL_VERIFICATION": self._call_verification,
            "FEE_WAIVER_ELIGIBILITY": self._fee_waiver_eligibility,
            "INTEREST_CHARGE_EXPLANATION": self._interest_charge_explanation,
            "PROMISE_TO_PAY_STATUS": self._promise_to_pay_status,
            "SETTLEMENT_STATUS": self._settlement_status,
            "LIMIT_CHANGE_HISTORY": self._limit_change_history,
            "CONSENTS_ON_FILE": self._consents_on_file,
        }

    # -- answering ---------------------------------------------------------
    def answer(self, account_id: str, query_code: str, *,
               params: dict | None = None, asked_by: str = "crm.agent") -> dict:
        entry = catalogue.BY_CODE.get(query_code)
        if not entry:
            raise NotFound("unknown query type", details={"query_code": query_code})
        if entry.category != "QUERY":
            raise ValidationFailed("that catalogue entry is not a query",
                                   details={"query_code": query_code})
        account = self.session.get(Account, account_id)
        if not account:
            raise NotFound("account not found", details={"account_id": account_id})

        params = params or {}
        missing = [p for p in entry.params if p not in params]
        if missing:
            raise ValidationFailed("query is missing required parameters",
                                   details={"missing": missing})

        handler = self.handlers.get(query_code)
        if not handler:
            raise NotFound("no handler for this query type",
                           details={"query_code": query_code})
        result = handler(account, params)

        request = self.log(account, entry, result, asked_by=asked_by)
        return {"query_code": query_code, "query_name": entry.name,
                "answered": True, "result": result,
                "service_request_id": request.service_request_id,
                "request_number": request.request_number,
                "sr_alias": f"SR-{request.request_number}" if request.request_number else request.service_request_id}

    def log(self, account: Account, entry, result: dict, *, asked_by: str
            ) -> ServiceRequest:
        from cms.services.teams import TeamService
        now = datetime.now(timezone.utc)
        team = TeamService(self.session).team_by_code(account.client_id, entry.team)
        request = ServiceRequest(
            service_request_id=new("service_request"),
            account_id=account.account_id, customer_id=account.customer_id,
            service_request_category="QUERY", service_request_type=entry.code,
            catalogue_code=entry.code, workflow_type="STP",
            subject=entry.name, service_request_status="RESOLVED",
            resolution="ANSWERED", priority="LOW", channel="CRM",
            created_by=asked_by, resolved_by=asked_by, resolved_at=now,
            assigned_team_id=team.team_id if team else None,
            sla_due_at=now + timedelta(hours=entry.sla_hours),
            response_payload=result)
        self.session.add(request)
        self.session.flush()
        return request

    # -- handlers ----------------------------------------------------------
    def _outstanding_balance(self, account, params):
        balance = self.ledger.balance(account.account_id)
        return {"total_outstanding_paise": balance.total_outstanding_paise,
                "billed_outstanding_paise": balance.billed_outstanding_paise,
                "unbilled_outstanding_paise": balance.unbilled_outstanding_paise}

    def _billed_outstanding(self, account, params):
        return {"billed_outstanding_paise":
                self.ledger.balance(account.account_id).billed_outstanding_paise}

    def _unbilled_outstanding(self, account, params):
        return {"unbilled_outstanding_paise":
                self.ledger.balance(account.account_id).unbilled_outstanding_paise}

    def _total_amount_due(self, account, params):
        bill = self.billing.current(account.account_id)
        if not bill:
            return {"bill": None, "total_amount_due_paise": 0}
        return {"bill_id": bill.bill_id, "bill_number": bill.bill_number,
                "total_amount_due_paise": bill.total_amount_due_paise,
                "payment_due_date": bill.payment_due_date.isoformat()}

    def _minimum_due(self, account, params):
        bill = self.billing.current(account.account_id)
        if not bill:
            return {"bill": None, "minimum_amount_due_paise": 0}
        return {"bill_id": bill.bill_id,
                "minimum_amount_due_paise": bill.minimum_amount_due_paise,
                "payment_due_date": bill.payment_due_date.isoformat()}

    def _payment_due_date(self, account, params):
        bill = self.billing.current(account.account_id)
        return {"payment_due_date": bill.payment_due_date.isoformat()
                if bill else None,
                "bill_id": bill.bill_id if bill else None}

    def _available_limit(self, account, params):
        limits = self.limits.snapshot(account.account_id)
        return {"open_to_buy_paise": limits["open_to_buy_paise"],
                "total_paise": limits["total_paise"],
                "used_paise": limits["used_paise"],
                "holds_paise": limits["total_holds_paise"]}

    def _cash_limit(self, account, params):
        limits = self.limits.snapshot(account.account_id)
        return {"cash_total_paise": limits["cash_total_paise"],
                "cash_used_paise": limits["cash_used_paise"],
                "cash_open_to_buy_paise": limits["cash_open_to_buy_paise"]}

    def _last_payment(self, account, params):
        return {"last_payment_date": account.last_payment_date.isoformat()
                if account.last_payment_date else None,
                "last_payment_paise": account.last_payment_paise}

    def _transaction_details(self, account, params):
        ref = params.get("transaction_ref")
        entry = self.session.scalar(
            select(LedgerEntry).where(LedgerEntry.account_id == account.account_id,
                                      LedgerEntry.entry_id == ref))
        if not entry:
            raise NotFound("transaction not found", details={"transaction_ref": ref})
        return {"entry_id": entry.entry_id,
                "posted_at": entry.posted_at.isoformat() if entry.posted_at else None,
                "type": entry.transaction_type, "code": entry.transaction_code,
                "direction": entry.entry_direction,
                "amount_paise": entry.transaction_amount_paise,
                "narrative": entry.narrative}

    def _statement_details(self, account, params):
        bill = self.billing.get(params["bill_id"])
        if bill.account_id != account.account_id:
            raise NotFound("bill not found on this account")
        return {"bill_id": bill.bill_id, "bill_number": bill.bill_number,
                "statement_date": bill.statement_date.isoformat(),
                "total_amount_due_paise": bill.total_amount_due_paise,
                "minimum_amount_due_paise": bill.minimum_amount_due_paise,
                "amount_paid_paise": bill.amount_paid_paise,
                "statement_pdf_url": f"/api/cms/v1/bills/{bill.bill_id}/statement.pdf"}

    def _emi_schedule(self, account, params):
        loans = self.loans.list_loans(account.account_id)
        active = [l for l in loans if l.loan_status in ("OPEN", "ACTIVE")]
        if not active:
            return {"loans": []}
        loan = active[0]
        return {"loan_id": loan.loan_id,
                "installments": [{"no": i.installment_no,
                                  "due_date": i.due_date.isoformat(),
                                  "total_paise": i.total_paise,
                                  "status": i.installment_status}
                                 for i in self.loans.schedule(loan.loan_id)]}

    def _loan_outstanding(self, account, params):
        loans = self.loans.list_loans(account.account_id)
        return {"loans": [{"loan_id": l.loan_id, "status": l.loan_status,
                           "outstanding_principal_paise": l.outstanding_principal_paise}
                          for l in loans],
                "total_paise": sum(l.outstanding_principal_paise for l in loans)}

    def _loan_eligibility(self, account, params):
        facts = self.loans._eligibility_facts(account, int(params["amount_paise"]),
                                              int(params["tenure_months"]))
        policy = self.loans.loan_policy(account.program_id)
        result = self.loans.policies.check(policy, facts)
        return {"eligible": result.passed, "failures": result.failures,
                "policy_code": policy.policy_code,
                "facts": {k: str(v) for k, v in result.facts_used.items()}}

    def _card_status(self, account, params):
        cards = list(self.session.scalars(
            select(Card).where(Card.account_id == account.account_id)))
        return {"cards": [{"card_id": c.card_id, "last_four": c.card_last_four_digits,
                           "status": c.card_status, "network": c.card_network}
                          for c in cards]}

    def _delinquency_status(self, account, params):
        record = self.delinquency.get(account.account_id)
        if not record:
            return {"dpd": 0, "bucket": "CURRENT"}
        return {"dpd": record.dpd, "bucket": record.bucket,
                "overdue_paise": record.overdue_amount_paise}

    def _describe_fee_rule(self, policy_code: str, rules: dict, gst_pct: float) -> str:
        r = rules or {}
        method = str(r.get("method") or r.get("calculation_method") or "").upper()
        parts: list[str] = []
        if method == "FLAT" or r.get("amount_paise") is not None or r.get("flat_amount_paise") is not None:
            amt = r.get("amount_paise") if r.get("amount_paise") is not None else r.get("flat_amount_paise", 0)
            parts.append(f"Flat INR {int(amt) / 100:,.2f}")
        elif r.get("mad_paid_percentage_bp") or r.get("mad_unpaid_percentage_bp"):
            mp = r.get("mad_paid_percentage_bp") or r.get("percentage_bp") or 0
            mu = r.get("mad_unpaid_percentage_bp") or r.get("percentage_bp") or 0
            parts.append(
                f"Revolving (MAD paid, < TAD): {float(mp) / 100:.2f}% APR | "
                f"Delinquent (MAD unpaid): {float(mu) / 100:.2f}% APR (excludes EMI Principal)"
            )
        elif method == "PERCENTAGE" or r.get("rate_bp") is not None or r.get("percentage_bp") is not None:
            bp = r.get("rate_bp") if r.get("rate_bp") is not None else r.get("percentage_bp", 0)
            parts.append(f"{float(bp) / 100:.2f}% of transaction/balance")
            if r.get("min_paise"):
                parts.append(f"min INR {int(r['min_paise']) / 100:,.2f}")
            if r.get("max_paise"):
                parts.append(f"max INR {int(r['max_paise']) / 100:,.2f}")
        elif method == "SLAB" or r.get("slabs"):
            slabs = r.get("slabs") or []
            slab_bits = []
            for s in slabs[:5]:
                lo = int(s.get("min_paise", 0)) / 100
                hi = s.get("max_paise")
                fee = int(s.get("amount_paise", s.get("fee_paise", 0))) / 100
                rng = f"INR {lo:,.0f}–{int(hi) / 100:,.0f}" if hi is not None else f"above INR {lo:,.0f}"
                slab_bits.append(f"{rng}: INR {fee:,.0f}")
            parts.append("Slab-based (" + "; ".join(slab_bits) + ")" if slab_bits else "Slab-based")
        elif r.get("monthly_rate_bp") or r.get("annual_rate_bp") or r.get("apr_bp"):
            m_bp = r.get("monthly_rate_bp")
            a_bp = r.get("annual_rate_bp") or r.get("apr_bp")
            if m_bp:
                parts.append(f"{float(m_bp) / 100:.2f}% per month")
            if a_bp:
                parts.append(f"{float(a_bp) / 100:.2f}% APR")
        else:
            parts.append("Configured program fee policy")

        code_u = (policy_code or "").upper()
        if "LATE" in code_u:
            parts.append("levied when Minimum Amount Due (MAD) is not paid by the payment due date")
        elif "FINANCIAL" in code_u or "INTEREST" in code_u:
            parts.append("levied daily on unpaid/revolving balance when Total Amount Due is not paid in full by the due date")
        elif "OVERLIMIT" in code_u:
            parts.append("levied when account utilisation exceeds the sanctioned credit limit")
        elif "CASH" in code_u:
            parts.append("levied on cash withdrawal / cash advance transactions")
        elif "REPLACEMENT" in code_u:
            parts.append("levied when opting for a physical card replacement")
        elif "FORECLOSURE" in code_u:
            parts.append("levied on remaining principal when foreclosing an open EMI/loan early")
        elif "PROCESSING" in code_u or "CONVERSION" in code_u:
            parts.append("levied when converting spends into an EMI / loan")
        elif "ANNUAL" in code_u or "JOINING" in code_u:
            parts.append("levied as periodic membership charge per program terms")

        if gst_pct:
            parts.append(f"+ {gst_pct:.0f}% GST")
        return ", ".join(parts)

    def _fee_explanation(self, account, params):
        from cms.models import Policy, Program

        prog = self.session.get(Program, account.program_id)
        gst_pct = (prog.gst_bp / 100.0) if prog and prog.gst_bp is not None else 18.0
        fee_policies = list(self.session.scalars(
            select(Policy).where(
                Policy.program_id == account.program_id,
                Policy.policy_category == "FEE",
                Policy.policy_status == "ACTIVE",
            ).order_by(Policy.policy_code)))
        pol_by_code = {p.policy_code: p for p in fee_policies}

        charges = self.fees.list(account.account_id)
        return {
            "gst_pct": gst_pct,
            "charges": [{
                "fee_charge_id": c.fee_charge_id,
                "type": c.fee_type,
                "status": getattr(c, "charge_status", None),
                "amount_paise": c.fee_amount_paise,
                "gst_paise": c.gst_paise,
                "total_paise": c.total_amount_paise,
                "created_at": c.created_at.isoformat(),
                "levy_basis": (
                    self._describe_fee_rule(c.fee_type, pol_by_code[c.fee_type].rules or {}, gst_pct)
                    if c.fee_type in pol_by_code
                    else f"Configured {c.fee_type} charge (+ {gst_pct:.0f}% GST)"
                ),
            } for c in charges],
            "program_fee_policies": [{
                "policy_code": p.policy_code,
                "policy_name": p.policy_name,
                "levy_basis": self._describe_fee_rule(p.policy_code, p.rules or {}, gst_pct),
                "rules": p.rules or {},
            } for p in fee_policies],
        }

    def _ticket_status(self, account, params):
        rows = list(self.session.scalars(
            select(ServiceRequest).where(ServiceRequest.account_id == account.account_id)
            .order_by(ServiceRequest.created_at.desc()).limit(20)))
        return {"requests": [{"id": r.service_request_id, "type": r.service_request_type,
                              "status": r.service_request_status,
                              "resolution": r.resolution} for r in rows]}

    def _surplus_balance(self, account, params):
        from cms.models import BeneficiaryBankAccount, Customer

        surplus_paise = self.ledger.surplus(account.account_id)
        cust = self.session.get(Customer, account.customer_id)
        bens = []
        if cust:
            rows = list(self.session.scalars(
                select(BeneficiaryBankAccount).where(
                    BeneficiaryBankAccount.relationship_id == cust.relationship_id,
                    BeneficiaryBankAccount.status == "ACTIVE")))
            bens = [{"beneficiary_id": b.beneficiary_id,
                     "bank_name": b.bank_name,
                     "account_number_masked": b.account_number_masked,
                     "ifsc_code": b.ifsc_code} for b in rows]
        return {"surplus_paise": surplus_paise, "beneficiaries": bens}

    def _billing_cycle_info(self, account, params):
        from cms.models import Program
        from cms.services.cycles import CycleService

        prog = self.session.get(Program, account.program_id)
        cycle = CycleService(self.session).current(account)
        return {
            "cycle_id": cycle.billing_cycle_id if cycle else None,
            "period_start": cycle.period_start.isoformat() if cycle else None,
            "period_end": cycle.period_end.isoformat() if cycle else None,
            "statement_date": cycle.period_end.isoformat() if cycle else None,
            "interest_free_days": prog.interest_free_days if prog else 0,
            "grace_days": prog.grace_days if prog else 0,
            "default_bill_type": prog.default_bill_type if prog else None,
        }

    def _block_code_status(self, account, params):
        from cms.services.blockcodes import BlockCodeService

        return BlockCodeService(self.session).effective(account.account_id)

    def _channel_controls_status(self, account, params):
        from cms.services.channel_limits import ChannelLimitService

        svc = ChannelLimitService(self.session)
        svc.ensure_defaults(account.account_id)
        return svc.snapshot(account.account_id)

    def _recent_transactions(self, account, params):
        from cms.models import Authorisation

        limit = int(params.get("limit") or 15)
        entries = list(self.session.scalars(
            select(LedgerEntry).where(LedgerEntry.account_id == account.account_id)
            .order_by(LedgerEntry.posted_at.desc()).limit(limit)))
        holds = list(self.session.scalars(
            select(Authorisation).where(
                Authorisation.account_id == account.account_id,
                Authorisation.authorisation_status == "AUTHORISED")
            .order_by(Authorisation.created_at.desc()).limit(10)))
        return {
            "postings": [{"entry_id": e.entry_id,
                          "transaction_code": e.transaction_code,
                          "ledger_code": e.ledger_code,
                          "direction": e.entry_direction,
                          "amount_paise": e.transaction_amount_paise,
                          "date": e.transaction_date.isoformat(),
                          "merchant_name": e.merchant_name,
                          "narrative": e.narrative} for e in entries],
            "pending_authorisations": [{"authorisation_id": a.authorisation_id,
                                        "amount_paise": a.authorisation_amount_paise,
                                        "channel": getattr(a, "transaction_channel", None),
                                        "merchant_name": a.merchant_name} for a in holds],
        }

    def _repayment_apportionment(self, account, params):
        from cms.models import RepaymentApportionment

        rows = list(self.session.scalars(
            select(RepaymentApportionment).where(
                RepaymentApportionment.account_id == account.account_id)
            .order_by(RepaymentApportionment.created_at.desc()).limit(25)))
        return {
            "applications": [{"apportionment_id": r.apportionment_id,
                              "bill_id": r.bill_id,
                              "component": r.component,
                              "ledger_code": r.ledger_code,
                              "amount_paise": r.amount_paise,
                              "strategy": r.strategy} for r in rows],
            "count": len(rows),
        }

    def _dispute_status(self, account, params):
        from cms.models import Dispute

        rows = list(self.session.scalars(
            select(Dispute).where(Dispute.account_id == account.account_id)
            .order_by(Dispute.created_at.desc()).limit(20)))
        return {
            "disputes": [{"dispute_id": d.dispute_id,
                          "stage": d.stage,
                          "amount_paise": d.amount_paise,
                          "provisional_credit_paise": d.provisional_credit_paise,
                          "reason": d.reason} for d in rows],
            "count": len(rows),
        }

    def _waiver_history(self, account, params):
        from cms.models import Waiver

        rows = list(self.session.scalars(
            select(Waiver).where(Waiver.account_id == account.account_id)
            .order_by(Waiver.created_at.desc()).limit(20)))
        return {
            "waivers": [{"waiver_id": w.waiver_id,
                         "waiver_type": w.waiver_type,
                         "policy_code": w.policy_code,
                         "waived_amount_paise": w.waived_amount_paise,
                         "gst_paise": w.gst_paise,
                         "reason": w.waiver_reason} for w in rows],
            "count": len(rows),
        }

    def _account_closure_readiness(self, account, params):
        from cms.services.accounts import AccountService

        blockers = AccountService(self.session).closure_blockers(account.account_id)
        return {
            "account_status": account.account_status,
            "account_lifecycle": account.account_lifecycle,
            "ready_to_close": len(blockers) == 0,
            "blockers": blockers,
        }

    def _loan_quote(self, account, params):
        entry_ids = params.get("entry_ids") or []
        if isinstance(entry_ids, str):
            entry_ids = [x.strip() for x in entry_ids.split(",") if x.strip()]
        quote = self.loans.quote_conversion(
            account.account_id,
            entry_ids=list(entry_ids),
            tenure_months=int(params["tenure_months"]),
        )
        return {
            "quote_id": quote.quote_id,
            "amount_paise": quote.amount_paise,
            "expires_at": quote.expires_at.isoformat() if quote.expires_at else None,
            **(quote.payload or {}),
        }

    def _last_billed_amount(self, account, params):
        bill = self.billing.current(account.account_id)
        if not bill:
            return {"billed": False, "message": "No statement has been generated yet."}
        return {
            "billed": True,
            "bill_id": bill.bill_id,
            "bill_number": bill.bill_number,
            "statement_date": bill.statement_date.isoformat(),
            "payment_due_date": bill.payment_due_date.isoformat(),
            "total_amount_due_paise": bill.total_amount_due_paise,
            "minimum_amount_due_paise": bill.minimum_amount_due_paise,
            "amount_paid_paise": bill.amount_paid_paise,
            "remaining_due_paise": max(0, bill.total_amount_due_paise - bill.amount_paid_paise),
            "bill_status": bill.bill_status,
        }

    def _bill_history(self, account, params):
        bills = list(self.session.scalars(
            select(Bill).where(Bill.account_id == account.account_id)
            .order_by(Bill.statement_date.desc()).limit(12)))
        return {
            "count": len(bills),
            "bills": [{
                "bill_id": b.bill_id,
                "bill_number": b.bill_number,
                "statement_date": b.statement_date.isoformat(),
                "payment_due_date": b.payment_due_date.isoformat(),
                "total_amount_due_paise": b.total_amount_due_paise,
                "minimum_amount_due_paise": b.minimum_amount_due_paise,
                "amount_paid_paise": b.amount_paid_paise,
                "bill_status": b.bill_status,
            } for b in bills],
        }

    def _unbilled_transactions(self, account, params):
        rows = list(self.session.scalars(
            select(LedgerEntry).where(
                LedgerEntry.account_id == account.account_id,
                LedgerEntry.is_billed.is_(False),
                LedgerEntry.ledger_code.notin_(("MERCHANT_PAYABLE", "BANK_CLEARING", "REWARDS_EXPENSE")),
            ).order_by(LedgerEntry.created_at.desc()).limit(30)))
        return {
            "count": len(rows),
            "transactions": [{
                "entry_id": e.entry_id,
                "transaction_code": e.transaction_code,
                "ledger_code": e.ledger_code,
                "direction": e.entry_direction,
                "amount_paise": e.billing_amount_paise,
                "date": e.transaction_date.isoformat(),
                "merchant_name": e.merchant_name,
                "narrative": e.narrative,
            } for e in rows],
        }

    def _pending_authorisations(self, account, params):
        from cms.models import Authorisation

        holds = list(self.session.scalars(
            select(Authorisation).where(
                Authorisation.account_id == account.account_id,
                Authorisation.authorisation_status == "AUTHORISED",
            ).order_by(Authorisation.created_at.desc()).limit(20)))
        return {
            "count": len(holds),
            "total_held_paise": sum(h.authorisation_amount_paise for h in holds),
            "authorisations": [{
                "authorisation_id": h.authorisation_id,
                "amount_paise": h.authorisation_amount_paise,
                "channel": getattr(h, "transaction_channel", None),
                "merchant_name": h.merchant_name,
                "created_at": h.created_at.isoformat() if h.created_at else None,
            } for h in holds],
        }

    def _rewards_balance(self, account, params):
        from cms.services.rewards import RewardService

        s = RewardService(self.session).summary(account.account_id)
        return {
            "offered": s["offered"],
            "points_balance": s["points_balance"],
            "cash_value_paise": s["cash_value_paise"],
            "rewards_liability_paise": s["rewards_liability_paise"],
            "min_redemption_points": s["min_redemption_points"],
        }

    def _rewards_history(self, account, params):
        from cms.services.rewards import RewardService

        return RewardService(self.session).summary(account.account_id)

    def _interest_and_apr_details(self, account, params):
        from cms.models import Policy, Program

        prog = self.session.get(Program, account.program_id)
        loan_pol = self.session.scalar(
            select(Policy).where(
                Policy.program_id == account.program_id,
                Policy.policy_category == "LOAN",
                Policy.policy_status == "ACTIVE",
            ).order_by(Policy.policy_version.desc()))
        fin_pol = self.session.scalar(
            select(Policy).where(
                Policy.program_id == account.program_id,
                Policy.policy_category == "FEE",
                Policy.policy_code == "FINANCIAL_CHARGE",
                Policy.policy_status == "ACTIVE",
            ).order_by(Policy.policy_version.desc()))
        return {
            "interest_free_days": prog.interest_free_days if prog else 0,
            "grace_days": prog.grace_days if prog else 0,
            "gst_bp": prog.gst_bp if prog else 1800,
            "loan_roi_bp": (loan_pol.rules or {}).get("roi_bp") if loan_pol else None,
            "revolving_charge_rules": (fin_pol.rules or {}) if fin_pol else None,
        }

    def _fee_schedule(self, account, params):
        from cms.models import Policy

        rows = list(self.session.scalars(
            select(Policy).where(
                Policy.program_id == account.program_id,
                Policy.policy_category == "FEE",
                Policy.policy_status == "ACTIVE",
            ).order_by(Policy.policy_code)))
        return {
            "count": len(rows),
            "fees": [{
                "policy_code": p.policy_code,
                "policy_name": p.policy_name,
                "rules": p.rules,
            } for p in rows],
        }

    def _loan_foreclosure_quote(self, account, params):
        from cms.models import Loan

        loan_id = params.get("loan_id")
        if not loan_id:
            ln = self.session.scalar(
                select(Loan).where(
                    Loan.account_id == account.account_id,
                    Loan.loan_status == "OPEN",
                ).order_by(Loan.created_at.desc()))
            loan_id = ln.loan_id if ln else None
        if not loan_id:
            return {"has_open_loan": False, "message": "No open loan found on this account."}
        fc = self.loans.quote_foreclosure(loan_id)
        return {
            "has_open_loan": True,
            "loan_id": loan_id,
            "foreclosure_id": fc.loan_foreclosure_id,
            "principal_paise": getattr(fc, "remaining_principal_paise", 0),
            "total_payable_paise": getattr(fc, "total_payable_paise", 0),
        }

    def _card_list_and_details(self, account, params):
        cards = list(self.session.scalars(
            select(Card).where(Card.account_id == account.account_id)
            .order_by(Card.created_at.desc())))
        return {
            "count": len(cards),
            "cards": [{
                "card_id": c.card_id,
                "last_four": c.card_last_four_digits,
                "network": c.card_network,
                "category": c.card_category,
                "variant": getattr(c, "card_variant", None),
                "status": c.card_status,
                "expiry_date": c.card_expiry_date.isoformat() if c.card_expiry_date else None,
            } for c in cards],
        }

    def _upi_handle_status(self, account, params):
        from cms.models import UpiHandle

        handles = list(self.session.scalars(
            select(UpiHandle).where(UpiHandle.account_id == account.account_id)))
        return {
            "count": len(handles),
            "handles": [{
                "upi_handle_id": h.upi_handle_id,
                "vpa": h.vpa,
                "status": h.handle_status,
            } for h in handles],
        }

    def _limit_utilisation_breakdown(self, account, params):
        return self.limits.snapshot(account.account_id)

    def _repayment_history(self, account, params):
        rows = list(self.session.scalars(
            select(LedgerEntry).where(
                LedgerEntry.account_id == account.account_id,
                LedgerEntry.ledger_code == "REPAYMENT",
                LedgerEntry.entry_direction == "C",
            ).order_by(LedgerEntry.created_at.desc()).limit(20)))
        return {
            "count": len(rows),
            "repayments": [{
                "entry_id": e.entry_id,
                "amount_paise": e.billing_amount_paise,
                "date": e.transaction_date.isoformat(),
                "narrative": e.narrative,
            } for e in rows],
        }

    def _communication_history(self, account, params):
        from cms.models import CommunicationLog

        rows = list(self.session.scalars(
            select(CommunicationLog).where(CommunicationLog.account_id == account.account_id)
            .order_by(CommunicationLog.created_at.desc()).limit(20)))
        return {
            "count": len(rows),
            "communications": [{
                "communication_id": c.communication_id,
                "channel": c.channel,
                "template": c.template,
                "recipient": c.recipient,
                "subject": c.subject,
                "delivery_status": c.delivery_status,
                "sent_at": c.sent_at.isoformat() if c.sent_at else None,
            } for c in rows],
        }

    def _profile_and_kyc_details(self, account, params):
        from cms.models import Customer, CustomerAddress

        cust = self.session.get(Customer, account.customer_id)
        addrs = list(self.session.scalars(
            select(CustomerAddress).where(CustomerAddress.customer_id == account.customer_id)))
        return {
            "customer_id": cust.customer_id if cust else None,
            "full_name": cust.customer_full_name if cust else None,
            "cif": cust.customer_cif if cust else None,
            "mobile": cust.customer_mobile_number if cust else None,
            "email": cust.customer_email_id if cust else None,
            "kyc_status": cust.customer_kyc_status if cust else None,
            "addresses": [{
                "address_type": a.address_type,
                "line1": a.line1,
                "city": a.city,
                "state": a.state,
                "pincode": a.pincode,
            } for a in addrs],
        }

    def _program_features_and_benefits(self, account, params):
        from cms.models import Product, Program
        from cms.services.rewards import RewardService

        prog = self.session.get(Program, account.program_id)
        prod = self.session.get(Product, prog.product_id) if prog else None
        rew_pol = RewardService(self.session).policy(account.program_id)
        return {
            "program_id": prog.program_id if prog else None,
            "program_name": prog.program_name if prog else None,
            "programme_code": prog.programme_code if prog else None,
            "product_type": prod.product_type if prod else None,
            "default_bill_type": prog.default_bill_type if prog else None,
            "interest_free_days": prog.interest_free_days if prog else 0,
            "grace_days": prog.grace_days if prog else 0,
            "gst_bp": prog.gst_bp if prog else 1800,
            "rewards_rules": (rew_pol.rules or {}) if rew_pol else None,
        }

    def _next_statement_date(self, account, params):
        from datetime import timedelta
        from cms.core import clock
        from cms.models import BillingCycle, Program

        today = clock.today()
        prog = self.session.get(Program, account.program_id)
        cyc = self.session.scalar(
            select(BillingCycle).where(
                BillingCycle.account_id == account.account_id,
                BillingCycle.cycle_status == "OPEN",
            ).order_by(BillingCycle.period_end.asc()))
        if not cyc:
            return {"open_cycle": False, "message": "No open billing cycle found."}
        if_days = prog.interest_free_days if prog else 20
        return {
            "open_cycle": True,
            "billing_cycle_id": cyc.billing_cycle_id,
            "period_start": cyc.period_start.isoformat(),
            "next_statement_date": cyc.period_end.isoformat(),
            "days_remaining": max(0, (cyc.period_end - today).days),
            "estimated_due_date": (cyc.period_end + timedelta(days=if_days)).isoformat(),
        }

    # -- offers, outreach, collections and profile history --------------------
    def _pre_approved_offers(self, account, params):
        from cms.services.offers import OPEN_OFFER_STATUSES, OfferService
        from cms.services.signals import SignalService

        svc = OfferService(self.session)
        svc.expire_stale()
        offers = svc.list(account_id=account.account_id, limit=20)
        open_ = [o for o in offers if o["status"] in OPEN_OFFER_STATUSES]
        # An open care signal pauses sales: say there is nothing to offer now
        # rather than pitch credit to a bereaved or vulnerable customer.
        if SignalService(self.session).active_for_account(account.account_id):
            return {"count": 0, "offers": [], "on_hold": True,
                    "message": "No offers can be taken up on this account right now."}
        return {"count": len(open_), "on_hold": False, "offers": [{
            "offer_id": o["offer_id"], "type": o["offer_type"], "label": o["label"],
            "headline": o["headline"], "amount_paise": o["amount_paise"],
            "tenure_months": o["tenure_months"], "rate_pct_annual": o["rate_pct_annual"],
            "valid_until": o["valid_until"], "status": o["status"]} for o in open_],
            "message": None if open_ else "There are no open offers on this account."}

    def _call_verification(self, account, params):
        from cms.models import OutboundCampaignTask, VoiceSession

        since = datetime.now(timezone.utc) - timedelta(days=7)
        tasks = list(self.session.scalars(select(OutboundCampaignTask).where(
            OutboundCampaignTask.account_id == account.account_id,
            OutboundCampaignTask.updated_at >= since)
            .order_by(OutboundCampaignTask.updated_at.desc()).limit(10)))
        purposes = {
            "PRE_DUE_REMINDER": "Payment due reminder",
            "COLLECTIONS_OTS": "Overdue payment",
            "SURPLUS_REFUND": "Refund of a credit balance",
            "DISPUTE_FORM": "Completing a dispute form",
            "FRAUD_ALERT": "Checking an unusual transaction",
            "CARD_ACTIVATION": "Activating a new card",
            "OFFER_INTIMATION": "A pre-approved offer",
        }
        calls = []
        for t in tasks:
            vs = self.session.get(VoiceSession, t.voice_session_id) if t.voice_session_id else None
            if vs is None and t.status in ("QUEUED", "EXPIRED", "CANCELLED", "SKIPPED"):
                continue  # never dialled: the bank has not called about this
            when = (vs.created_at if vs else t.updated_at)
            calls.append({"purpose": purposes.get(t.campaign_type, t.campaign_type.title()),
                          "campaign_type": t.campaign_type, "status": t.status,
                          "called_at": when.isoformat() if when else None})
        return {
            "called_recently": bool(calls), "calls": calls, "window_days": 7,
            "safety": ("The bank never asks for an OTP, PIN, CVV, password or full card "
                       "number on a call. If a caller did, it was not the bank."),
        }

    def _fee_waiver_eligibility(self, account, params):
        from cms.models import Policy
        from cms.services.sr_policy import ServiceRequestPolicyService

        policies = [p for p in self.session.scalars(select(Policy).where(
            Policy.program_id == account.program_id, Policy.policy_status == "ACTIVE",
            Policy.policy_category == "SERVICE_REQUEST"))
            if (p.rules or {}).get("service_request_code") == "FEE_WAIVER"
            and (p.rules or {}).get("attached_fee_policy_code")]
        srp = ServiceRequestPolicyService(self.session)
        facts = srp.account_facts(account)
        out = []
        for pol in sorted(policies, key=lambda p: p.policy_code):
            rules = pol.rules or {}
            gating = rules.get("gating_criteria") or {}
            checks, failures = srp.gating_checks(account, "FEE_WAIVER", gating, facts)
            need_spend = max(0, int(gating.get("min_cycle_txn_value_paise") or 0)
                             - int(facts.get("cycle_txn_value_paise") or 0))
            need_txns = max(0, int(gating.get("min_cycle_txn_count") or 0)
                            - int(facts.get("cycle_txn_count") or 0))
            fee_code = rules["attached_fee_policy_code"]
            out.append({
                "fee_code": fee_code,
                "fee": fee_code.replace("_", " ").title(),
                "eligible": not failures,
                "still_to_spend_paise": need_spend,
                "still_to_transact": need_txns,
                "unmet": [c["label"] for c in checks if not c["passed"]],
            })
        return {"count": len(out), "fees": out,
                "cycle_spend_paise": int(facts.get("cycle_txn_value_paise") or 0),
                "cycle_txn_count": int(facts.get("cycle_txn_count") or 0),
                "message": None if out else "No fee on this card can be waived on request."}

    def _interest_charge_explanation(self, account, params):
        from cms.models import FeeCharge, FinancialCharge, LatePaymentCharge

        rows = list(self.session.scalars(select(FinancialCharge).where(
            FinancialCharge.account_id == account.account_id)
            .order_by(FinancialCharge.accrual_date.desc()).limit(120)))
        accruing = [r for r in rows if r.charge_state == "ACCRUED"]
        charged = [r for r in rows if r.charge_state == "LIQUIDATED"]
        last_on = max((r.liquidated_on for r in charged if r.liquidated_on), default=None)
        last = [r for r in charged if r.liquidated_on == last_on] if last_on else []

        def period(items):
            if not items:
                return None
            fee = None
            ids = {r.fee_charge_id for r in items if r.fee_charge_id}
            if ids:
                fee = self.session.get(FeeCharge, next(iter(ids)))
            return {
                "from": min(r.accrual_date for r in items).isoformat(),
                "to": max(r.accrual_date for r in items).isoformat(),
                "days": len(items),
                "average_balance_paise": sum(r.basis_paise for r in items) // len(items),
                "rate_pct_annual": round(items[0].rate_bp / 100, 2),
                "interest_paise": sum(r.amount_paise for r in items),
                "gst_paise": fee.gst_paise if fee else None,
            }

        late = list(self.session.scalars(select(LatePaymentCharge).where(
            LatePaymentCharge.account_id == account.account_id)
            .order_by(LatePaymentCharge.accrual_date.desc()).limit(6)))
        bill = self.billing.current(account.account_id)
        unpaid = bool(bill and bill.amount_paid_paise < bill.total_amount_due_paise)
        return {
            "last_interest_charged": period(last),
            "liquidated_on": last_on.isoformat() if last_on else None,
            "interest_accruing_now": period(accruing),
            "late_payment_charges": [{
                "bill_id": r.bill_id, "date": r.accrual_date.isoformat(),
                "overdue_balance_paise": r.basis_paise, "charge_paise": r.amount_paise,
                "gst_paise": r.gst_paise, "state": r.charge_state} for r in late],
            "last_bill_paid_in_full": (not unpaid) if bill else None,
            "why": ("Interest is charged every day on purchases and cash withdrawals that "
                    "were not paid in full by the due date, at the yearly rate shown. "
                    "A late payment charge applies when not even the minimum due was "
                    "paid by the due date."),
        }

    def _promise_to_pay_status(self, account, params):
        from cms.models import CollectionAction, OutboundCampaignTask
        from cms.services.collections import CollectionsService

        cs = CollectionsService(self.session)
        out = []
        for a in self.session.scalars(select(CollectionAction).where(
                CollectionAction.account_id == account.account_id,
                CollectionAction.action_type == "PTP")
                .order_by(CollectionAction.acted_at.desc()).limit(10)):
            st = cs.ptp_status(a)
            out.append({"source": "COLLECTIONS", "made_on": a.acted_at.isoformat(),
                        "promised_date": a.ptp_date.isoformat() if a.ptp_date else None,
                        "promised_paise": a.ptp_amount_paise, **st})
        # Promises taken on outbound voice calls are kept on the call task.
        for t in self.session.scalars(select(OutboundCampaignTask).where(
                OutboundCampaignTask.account_id == account.account_id,
                OutboundCampaignTask.ptp_date.is_not(None))
                .order_by(OutboundCampaignTask.updated_at.desc()).limit(10)):
            if any(p["promised_date"] == t.ptp_date.isoformat()
                   and p["promised_paise"] == t.ptp_amount_paise for p in out):
                continue
            probe = CollectionAction(account_id=t.account_id, acted_at=t.updated_at,
                                     ptp_date=t.ptp_date, ptp_amount_paise=t.ptp_amount_paise)
            st = cs.ptp_status(probe)
            out.append({"source": "CALL", "made_on": t.updated_at.isoformat(),
                        "promised_date": t.ptp_date.isoformat(),
                        "promised_paise": t.ptp_amount_paise, **st})
        out.sort(key=lambda p: p["made_on"], reverse=True)
        return {"count": len(out), "promises": out,
                "open": next((p for p in out if p["status"] == "OPEN"), None)}

    def _settlement_status(self, account, params):
        from cms.models import OtsCase
        from cms.services.collections import CollectionsService

        cs = CollectionsService(self.session)
        cases = []
        for c in self.session.scalars(select(OtsCase).where(
                OtsCase.account_id == account.account_id)
                .order_by(OtsCase.created_at.desc()).limit(5)):
            paid = cs._paid_since(account.account_id, c.created_at)
            cases.append({"ots_case_id": c.ots_case_id, "status": c.status,
                          "outstanding_at_agreement_paise": c.total_outstanding_paise,
                          "settlement_paise": c.agreed_settlement_paise,
                          "waived_paise": c.waived_amount_paise,
                          "pay_by": c.payment_due_date.isoformat(),
                          "paid_since_paise": paid,
                          "left_to_pay_paise": max(0, c.agreed_settlement_paise - paid)})
        pending = [{"service_request_id": r.service_request_id,
                    "status": r.service_request_status,
                    "raised_at": r.created_at.isoformat() if r.created_at else None}
                   for r in self.session.scalars(select(ServiceRequest).where(
                       ServiceRequest.account_id == account.account_id,
                       ServiceRequest.catalogue_code == "ONE_TIME_SETTLEMENT",
                       ServiceRequest.service_request_status.in_(
                           ("OPEN", "PENDING_APPROVAL", "IN_PROGRESS"))))]
        return {"settlements": cases, "requests_awaiting_decision": pending,
                "message": None if cases or pending
                else "There is no settlement on this account."}

    def _limit_change_history(self, account, params):
        from cms.models import AccountLimitAudit

        rows = [r for r in self.session.scalars(select(AccountLimitAudit).where(
            AccountLimitAudit.account_id == account.account_id)
            .order_by(AccountLimitAudit.created_at.desc()).limit(500))
            if r.account_new_allocated_limit != r.account_old_allocated_limit][:12]
        return {"count": len(rows), "changes": [{
            "date": r.created_at.isoformat() if r.created_at else None,
            "old_limit_paise": r.account_old_allocated_limit,
            "new_limit_paise": r.account_new_allocated_limit,
            "direction": "UP" if r.account_new_allocated_limit > r.account_old_allocated_limit
            else "DOWN",
            "reason": r.change_reason, "changed_by": r.changed_by} for r in rows]}

    def _consents_on_file(self, account, params):
        from cms.models import CustomerConsent

        rows = list(self.session.scalars(select(CustomerConsent).where(
            CustomerConsent.customer_id == account.customer_id)
            .order_by(CustomerConsent.customer_consent_timestamp.desc())))
        return {"count": len(rows), "consents": [{
            "type": r.customer_consent_type,
            "label": _CONSENT_LABELS.get(r.customer_consent_type,
                                         r.customer_consent_type.replace("_", " ").capitalize()),
            "version": r.customer_consent_version,
            "given_at": r.customer_consent_timestamp.isoformat()
            if r.customer_consent_timestamp else None,
            "remarks": r.remarks} for r in rows]}
