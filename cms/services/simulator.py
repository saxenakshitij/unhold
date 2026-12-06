"""Simulation.

A sandbox that drives the *real* engine: accounts, transactions and loans are
created through the same services the bank uses, and time advances by running the
actual end-of-day and start-of-day batch. Bills appear because the billing-cycle
job runs, not because the simulator fakes one.

Posting timestamps follow the wall clock; the batch runs on simulated business
dates and every statement is dated on the configured cycle date.
"""
from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from cms.core import clock
from cms.core.errors import Conflict, NotFound
from cms.core.ids import new
from cms.models import (Account, Client, Customer, Product, Program, Simulation,
                        SimulationAccount)
from cms.services.accounts import AccountService
from cms.services.activity import log_account_activity
from cms.services.authorisations import AuthorisationService, SettlementService
from cms.services.billing import BillingService
from cms.services.customers import CustomerService
from cms.services.jobs import JobService
from cms.services.ledger import LedgerService
from cms.services.loans import LoanService


class SimulatorService:
    def __init__(self, session: Session):
        self.session = session
        self.accounts = AccountService(session)
        self.customers = CustomerService(session)
        self.ledger = LedgerService(session)
        self.billing = BillingService(session)
        self.loans = LoanService(session)

    # -- lifecycle ---------------------------------------------------------
    def create(self, *, client_id: str, name: str,
               start_date: date | None = None, created_by: str = "simulator"
               ) -> Simulation:
        client = self.session.get(Client, client_id)
        if not client:
            raise NotFound("client not found", details={"client_id": client_id})
        start = start_date or clock.today()
        simulation = Simulation(
            simulation_id=new("simulation"), client_id=client_id,
            simulation_name=name, start_date=start, current_date=start,
            simulation_status="ACTIVE", created_by=created_by)
        self.session.add(simulation)
        self.session.flush()
        return simulation

    def get(self, simulation_id: str) -> Simulation:
        simulation = self.session.get(Simulation, simulation_id)
        if not simulation:
            raise NotFound("simulation not found",
                           details={"simulation_id": simulation_id})
        return simulation

    def add_account(self, simulation_id: str, *, program_id: str,
                    customer_name: str | None = None, mobile: str | None = None,
                    allocated_limit_paise: int = 10_000_000,
                    cash_limit_paise: int = 2_000_000,
                    dob: date | None = None) -> Account:
        simulation = self.get(simulation_id)
        program = self.session.get(Program, program_id)
        if not program:
            raise NotFound("program not found", details={"program_id": program_id})

        name = customer_name or f"Sim {simulation.simulation_name}"
        phone = mobile or f"9{abs(hash(simulation_id + name)) % 1_000_000_000:09d}"
        first, _, last = name.partition(" ")
        with clock.at(simulation.current_date):
            relationship = self.customers.create_relationship(
                client_id=simulation.client_id, full_name=name, mobile=phone)
            customer = self.customers.open_customer(
                relationship_id=relationship.relationship_id, program_id=program_id,
                first_name=first, last_name=last or "Sim", mobile=phone, dob=dob)
            account = self.accounts.create(
                customer_id=customer.customer_id, program_id=program_id,
                allocated_limit_paise=allocated_limit_paise,
                cash_limit_paise=cash_limit_paise,
                open_date=simulation.current_date)

        product = self.session.get(Product, program.product_id)
        if product and product.product_type in ("CREDIT_CARD", "CREDIT_LINE",
                                                "PREPAID_CARD"):
            from cms.services.cards import CardService

            CardService(self.session).issue(account.account_id,
                                            customer_name=name.upper())

        self.session.add(SimulationAccount(
            link_id=new("sim_link"), simulation_id=simulation_id,
            account_id=account.account_id, program_id=program_id))
        log_account_activity(
            self.session,
            account_id=account.account_id,
            simulation_id=simulation_id,
            simulation_date=simulation.current_date,
            activity_kind="PROCESS",
            action_name="ACCOUNT_CREATE",
            actor=simulation.created_by or "simulator",
            details={
                "program_id": program_id,
                "allocated_limit_paise": allocated_limit_paise,
                "cash_limit_paise": cash_limit_paise,
                "customer_name": name,
            },
        )
        self.session.flush()
        return account

    # -- activity ----------------------------------------------------------
    def transact(self, simulation_id: str, *, account_id: str, amount_paise: int,
                 merchant: str = "Simulated merchant", channel: str = "ECOM") -> dict:
        simulation = self.get(simulation_id)
        self._assert_member(simulation_id, account_id)
        with clock.at(simulation.current_date):
            auth = AuthorisationService(self.session).authorise(
                account_id=account_id, amount_paise=amount_paise, channel=channel,
                merchant_name=merchant)
            settlement = SettlementService(self.session).settle(auth.authorisation_id)
            entries = self.ledger.entries_of(settlement.voucher_id)
            log_account_activity(
                self.session,
                account_id=account_id,
                simulation_id=simulation_id,
                simulation_date=simulation.current_date,
                activity_kind="API",
                action_name="AUTHORISE_AND_SETTLE",
                actor=simulation.created_by or "simulator",
                details={
                    "merchant": merchant,
                    "channel": channel,
                    "amount_paise": amount_paise,
                    "authorisation_id": auth.authorisation_id,
                    "settlement_id": settlement.settlement_id,
                    "voucher_id": settlement.voucher_id,
                },
            )
        return {"authorisation_id": auth.authorisation_id,
                "settlement_id": settlement.settlement_id,
                "amount_paise": amount_paise,
                "value_date": simulation.current_date.isoformat(),
                "billing_cycle_id": (entries[0].billing_cycle_id if entries else None),
                "voucher_id": settlement.voucher_id}

    def create_loan(self, simulation_id: str, *, account_id: str, entry_id: str,
                    tenure_months: int = 9, consent_ref: str = "SIM-CONSENT") -> dict:
        simulation = self.get(simulation_id)
        self._assert_member(simulation_id, account_id)
        with clock.at(simulation.current_date):
            quote = self.loans.quote_conversion(account_id, entry_ids=[entry_id],
                                                tenure_months=tenure_months)
            loan = self.loans.convert(account_id, quote_id=quote.quote_id,
                                      consent_ref=consent_ref)
            log_account_activity(
                self.session,
                account_id=account_id,
                simulation_id=simulation_id,
                simulation_date=simulation.current_date,
                activity_kind="API",
                action_name="LOAN_CONVERT",
                actor=simulation.created_by or "simulator",
                details={
                    "loan_id": loan.loan_id,
                    "entry_id": entry_id,
                    "tenure_months": tenure_months,
                    "principal_paise": loan.principal_paise,
                    "emi_amount_paise": loan.emi_amount_paise,
                },
            )
        return {"loan_id": loan.loan_id, "principal_paise": loan.principal_paise,
                "emi_amount_paise": loan.emi_amount_paise,
                "installments": len(self.loans.schedule(loan.loan_id))}

    # -- time --------------------------------------------------------------
    def advance(self, simulation_id: str, *, days: int = 1) -> dict:
        simulation = self.get(simulation_id)
        if days < 1:
            raise Conflict("advance needs at least one day", code="INVALID_DAYS")
        runs = []
        service = JobService(self.session)
        sim_account_ids = [
            link.account_id for link in self.session.scalars(
                select(SimulationAccount).where(
                    SimulationAccount.simulation_id == simulation_id))
        ]
        for _ in range(days):
            next_date = simulation.current_date + timedelta(days=1)
            try:
                with clock.at(next_date):
                    run = service.run_day(next_date, actor="simulator",
                                          simulation_id=simulation_id,
                                          account_ids=sim_account_ids)
                runs.append({"business_date": next_date.isoformat(),
                             "day_type": run.day_type, "status": run.day_run_status,
                             "jobs": [{"job_code": j.job_code, "status": j.job_run_status}
                                      for j in service.runs(run.day_run_id)]})
            except Conflict as exc:
                runs.append({"business_date": next_date.isoformat(),
                             "day_type": "SKIPPED", "status": exc.code})
            simulation.current_date = next_date
            self.session.flush()
        return {"simulation_id": simulation_id,
                "current_date": simulation.current_date.isoformat(),
                "days_advanced": days, "runs": runs}

    # -- views -------------------------------------------------------------
    def state(self, simulation_id: str) -> dict:
        simulation = self.get(simulation_id)
        links = list(self.session.scalars(
            select(SimulationAccount).where(
                SimulationAccount.simulation_id == simulation_id)))
        accounts = []
        for link in links:
            account = self.session.get(Account, link.account_id)
            customer = self.session.get(Customer, account.customer_id)
            balance = self.ledger.balance(account.account_id)
            bills = self.billing.list_bills(account.account_id, limit=6)
            accounts.append({
                "account_id": account.account_id,
                "customer_name": customer.customer_full_name,
                "program_id": account.program_id,
                "outstanding_paise": balance.total_outstanding_paise,
                "billed_paise": balance.billed_outstanding_paise,
                "bills": [{"bill_id": b.bill_id, "number": b.bill_number,
                           "statement_date": b.statement_date.isoformat(),
                           "total_due_paise": b.total_amount_due_paise,
                           "status": b.bill_status} for b in bills],
            })
        return {"simulation_id": simulation_id,
                "name": simulation.simulation_name,
                "start_date": simulation.start_date.isoformat(),
                "current_date": simulation.current_date.isoformat(),
                "accounts": accounts}

    def _assert_member(self, simulation_id: str, account_id: str) -> None:
        link = self.session.scalar(
            select(SimulationAccount).where(
                SimulationAccount.simulation_id == simulation_id,
                SimulationAccount.account_id == account_id))
        if not link:
            raise Conflict("account does not belong to this simulation",
                           code="ACCOUNT_NOT_IN_SIMULATION",
                           details={"account_id": account_id})
