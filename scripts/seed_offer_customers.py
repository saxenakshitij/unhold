"""Add healthy Sapphiro customers and generate offers for them through the real offer engine.

The seeded Sapphiro book is delinquent or too new for the offer policies' gating
(no current delinquency, account age 90/180 days), so no offer qualifies. This adds
six year-old, current customers with a recent large purchase, then runs
``OfferService.generate`` for every Sapphiro offer type. Synthetic demo data only.

    .venv/bin/python scripts/seed_offer_customers.py
"""
from __future__ import annotations

import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select  # noqa: E402

from cms.core.db import session_scope  # noqa: E402
from cms.models import Client, Customer, CustomerAddress, Program  # noqa: E402
from cms.services.accounts import AccountService  # noqa: E402
from cms.services.authorisations import AuthorisationService, SettlementService  # noqa: E402
from cms.services.customers import CustomerService  # noqa: E402
from cms.services.offers import OfferService  # noqa: E402

PEOPLE = [  # first, last, mobile, state, limit (₹), purchase (₹), merchant
    ("Meera", "Iyer", "9811100001", "Karnataka", 300_000, 42_000, "Croma Electronics"),
    ("Rohan", "Kapoor", "9811100002", "Delhi", 250_000, 18_500, "MakeMyTrip"),
    ("Sana", "Qureshi", "9811100003", "Maharashtra", 400_000, 65_000, "Apple Store BKC"),
    ("Vikram", "Joshi", "9811100004", "Haryana", 200_000, 12_000, "Decathlon"),
    ("Ananya", "Bose", "9811100005", "Karnataka", 350_000, 27_900, "Reliance Digital"),
    ("Kabir", "Malhotra", "9811100006", "Delhi", 500_000, 89_000, "Tanishq"),
]


def main() -> None:
    with session_scope() as s:
        sap = s.scalar(select(Program).where(Program.program_name.like("Sapphiro%")))
        client = s.scalar(select(Client))
        cs = CustomerService(s)
        made = 0
        for first, last, mobile, state, limit, spend, merchant in PEOPLE:
            if s.scalar(select(Customer).where(Customer.customer_mobile_number == mobile)):
                continue
            rel = cs.create_relationship(client_id=client.client_id, full_name=f"{first} {last}", mobile=mobile)
            cust = cs.open_customer(relationship_id=rel.relationship_id, program_id=sap.program_id,
                                    first_name=first, last_name=last, mobile=mobile)
            s.add(CustomerAddress(customer_address_id=f"cad_offer_{mobile}", customer_id=cust.customer_id,
                                  customer_address_type="CURRENT", customer_address_line1="Demo address",
                                  customer_address_city=state, customer_address_state=state,
                                  customer_address_country="IN", customer_address_pincode="560001"))
            acc = AccountService(s).create(customer_id=cust.customer_id, program_id=sap.program_id,
                                           allocated_limit_paise=limit * 100, cash_limit_paise=limit * 20,
                                           open_date=date.today() - timedelta(days=400))
            auth = AuthorisationService(s).authorise(account_id=acc.account_id, amount_paise=spend * 100,
                                                     merchant_name=merchant)
            SettlementService(s).settle(auth.authorisation_id)
            made += 1
        s.flush()
        print(f"customers added: {made}")
        svc = OfferService(s)
        for t in ("CREDIT_LIMIT_INCREASE", "EMI_CONVERSION", "PERSONAL_LOAN"):
            r = svc.generate(sap.program_id, t, actor="offer.engine")
            print(f"{t}: {r['created']} offers generated; skipped {r['skipped']}")


if __name__ == "__main__":
    main()
