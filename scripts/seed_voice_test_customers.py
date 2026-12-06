"""Add test customers for the outbound voice screens (Collections Voice and Offer Calls).

* Two overdue Sapphiro Credit Card customers, aged through the real end-of-day batch by the
  Book Simulator, so their bills, late fees, overdue amounts and days past due are real:
  one in bucket 30-59 and one in bucket 60-89. (Bills fall due on the 25th, so days past due
  land on whole cycles, e.g. 42 and 72, not on arbitrary values.)
* Three healthy Sapphiro customers with a recent purchase, given pre-approved offers by the
  real offer engine (credit limit increase, EMI conversion, personal loan, as each qualifies).

Synthetic demo data only. Safe to rerun: customers whose mobile number already exists are skipped.

    .venv/bin/python scripts/seed_voice_test_customers.py
"""
from __future__ import annotations

import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select  # noqa: E402

from cms.core import clock  # noqa: E402
from cms.core.db import session_scope  # noqa: E402
from cms.models import (Account, Client, Customer, CustomerAddress, Delinquency, Offer,  # noqa: E402
                        Program)
from cms.services.accounts import AccountService  # noqa: E402
from cms.services.authorisations import AuthorisationService, SettlementService  # noqa: E402
from cms.services.customers import CustomerService  # noqa: E402
from cms.services.delinquency import DelinquencyService  # noqa: E402
from cms.services.ledger import LedgerService  # noqa: E402
from cms.services.offers import OfferService  # noqa: E402
from cms.services.simulator import SimulatorService  # noqa: E402

PROGRAM = "prog_sapphiro_cc"

# name, mobile, state, days since the account opened, purchase (rupees), merchant
OVERDUE = [
    ("Rahul Bhatia", "9812000072", "Maharashtra", 110, 28_000, "Vijay Sales"),   # bucket 60-89
    ("Pooja Shetty", "9812000042", "Karnataka", 80, 15_500, "Lifestyle Stores"),  # bucket 30-59
]
# name, mobile, state, limit (rupees), purchase (rupees), merchant
WITH_OFFERS = [
    ("Nikhil Arora", "9812100001", "Delhi", 300_000, 48_000, "Croma Electronics"),
    ("Fatima Sheikh", "9812100002", "Telangana", 250_000, 22_500, "Ajio"),
    ("Arvind Iyengar", "9812100003", "Tamil Nadu", 400_000, 61_000, "Apple Store BKC"),
]


def _exists(s, mobile: str) -> bool:
    return s.scalar(select(Customer).where(Customer.customer_mobile_number == mobile)) is not None


def _address(s, customer_id: str, state: str) -> None:
    s.add(CustomerAddress(customer_address_id=f"cad_vt_{customer_id[-12:]}", customer_id=customer_id,
                          customer_address_type="CURRENT", customer_address_line1="Demo address",
                          customer_address_city=state, customer_address_state=state,
                          customer_address_country="IN", customer_address_pincode="560001"))


def seed_overdue(s, client_id: str) -> list[str]:
    todo = [p for p in OVERDUE if not _exists(s, p[1])]
    if not todo:
        return []
    today = clock.today()
    sim = SimulatorService(s)
    start = max(p[3] for p in todo)
    run = sim.create(client_id=client_id, name="Voice test customers (overdue)",
                     start_date=today - timedelta(days=start))
    made, current = [], start
    for name, mobile, state, age, spend, merchant in sorted(todo, key=lambda p: -p[3]):
        if current > age:
            sim.advance(run.simulation_id, days=current - age)
            current = age
        dob = date(1980, 1, 1) + timedelta(days=int(mobile[-4:]) * 7 % 9000)
        acc = sim.add_account(run.simulation_id, program_id=PROGRAM, customer_name=name, mobile=mobile,
                              dob=dob, allocated_limit_paise=15_000_000, cash_limit_paise=3_000_000)
        sim.transact(run.simulation_id, account_id=acc.account_id, amount_paise=spend * 100,
                     merchant=merchant, channel="POS")
        _address(s, acc.customer_id, state)
        made.append(acc.account_id)
    sim.advance(run.simulation_id, days=current)          # the real batch, day by day, up to today
    for aid in made:
        DelinquencyService(s).recompute(aid, as_of=today)
    return made


def seed_offers(s, client_id: str) -> list[str]:
    cs = CustomerService(s)
    made = []
    for name, mobile, state, limit, spend, merchant in WITH_OFFERS:
        if _exists(s, mobile):
            continue
        first, _, last = name.partition(" ")
        rel = cs.create_relationship(client_id=client_id, full_name=name, mobile=mobile)
        cust = cs.open_customer(relationship_id=rel.relationship_id, program_id=PROGRAM,
                                first_name=first, last_name=last, mobile=mobile)
        _address(s, cust.customer_id, state)
        acc = AccountService(s).create(customer_id=cust.customer_id, program_id=PROGRAM,
                                       allocated_limit_paise=limit * 100, cash_limit_paise=limit * 20,
                                       open_date=clock.today() - timedelta(days=400))
        auth = AuthorisationService(s).authorise(account_id=acc.account_id, amount_paise=spend * 100,
                                                 merchant_name=merchant)
        SettlementService(s).settle(auth.authorisation_id)
        made.append(acc.account_id)
    s.flush()
    if made:
        svc = OfferService(s)
        for t in ("CREDIT_LIMIT_INCREASE", "EMI_CONVERSION", "PERSONAL_LOAN"):
            svc.generate(PROGRAM, t, actor="offer.engine", account_ids=made)
    return made


def report(s, mobiles: list[str]) -> None:
    for mobile in mobiles:
        cust = s.scalar(select(Customer).where(Customer.customer_mobile_number == mobile))
        if not cust:
            continue
        acc = s.scalar(select(Account).where(Account.customer_id == cust.customer_id))
        d = s.scalar(select(Delinquency).where(Delinquency.account_id == acc.account_id))
        offers = [f"{o.offer_type.replace('_', ' ').lower()} ₹{o.amount_paise / 100:,.0f}"
                  for o in s.scalars(select(Offer).where(Offer.account_id == acc.account_id))]
        bal = LedgerService(s).balance(acc.account_id).total_outstanding_paise
        line = (f"{cust.customer_full_name:<16} mobile …{mobile[-4:]}  account {acc.account_number}  "
                f"outstanding ₹{bal / 100:,.2f}")
        if d and d.dpd:
            line += f"  · {d.dpd} DPD ({d.bucket}), overdue ₹{d.overdue_amount_paise / 100:,.2f}"
        if offers:
            line += "  · offers: " + ", ".join(offers)
        print(line)


def main() -> None:
    with session_scope() as s:
        if not s.get(Program, PROGRAM):
            sys.exit(f"{PROGRAM} is missing; seed the demo first (make seed)")
        client_id = s.scalar(select(Client)).client_id
        a = seed_overdue(s, client_id)
        b = seed_offers(s, client_id)
        print(f"overdue customers added: {len(a)} · customers with offers added: {len(b)}")
        report(s, [p[1] for p in OVERDUE] + [p[1] for p in WITH_OFFERS])


if __name__ == "__main__":
    main()
