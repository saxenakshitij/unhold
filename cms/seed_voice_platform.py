"""Seed the Collections Voice and Offer Calls platform on an empty database.

A fresh deployment boots with the demo book (``cms.bootstrap``) but nothing in Agent Studio or
Campaigns, and the offer engine has not generated any offers, so Voice Footprint and the consumer
app's incoming calls would have nobody to call. ``ensure_voice_platform`` fills that in, once:

1. Voice test customers: two overdue Sapphiro customers aged through the real end-of-day batch
   (bills fall due on the 25th, so they land on whole cycles such as 42 and 72 days past due), and
   three healthy customers given pre-approved offers by the real offer engine.
2. Offer-engine offers (credit limit increase, EMI conversion, personal loan) for every program
   whose offer policy allows them, if the engine has never generated any.
3. The published Collections and Offers agents from ``cms/fixtures/voice_platform.json``.
4. The running campaigns from the same file, launched now with dates starting today.

Every step is skipped when its data already exists, so it is safe on every boot. It never changes
an existing agent, campaign or customer.

    .venv/bin/python -m cms.seed_voice_platform
"""
from __future__ import annotations

import json
import logging
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from cms.core import clock
from cms.models import (Account, Client, Customer, CustomerAddress, Delinquency, Offer, Program)

logger = logging.getLogger(__name__)

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "voice_platform.json"
ACTOR = "bootstrap"
PROGRAM = "prog_sapphiro_cc"
ENGINE_OFFER_TYPES = ("CREDIT_LIMIT_INCREASE", "EMI_CONVERSION", "PERSONAL_LOAN")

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


# ---------------------------------------------------------------- test customers
def _exists(s: Session, mobile: str) -> bool:
    return s.scalar(select(Customer).where(Customer.customer_mobile_number == mobile)) is not None


def _address(s: Session, customer_id: str, state: str) -> None:
    s.add(CustomerAddress(customer_address_id=f"cad_vt_{customer_id[-12:]}", customer_id=customer_id,
                          customer_address_type="CURRENT", customer_address_line1="Demo address",
                          customer_address_city=state, customer_address_state=state,
                          customer_address_country="IN", customer_address_pincode="560001"))


def seed_overdue(s: Session, client_id: str) -> list[str]:
    from cms.services.delinquency import DelinquencyService
    from cms.services.simulator import SimulatorService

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


def seed_offers(s: Session, client_id: str) -> list[str]:
    from cms.services.accounts import AccountService
    from cms.services.authorisations import AuthorisationService, SettlementService
    from cms.services.customers import CustomerService
    from cms.services.offers import OfferService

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
        for t in ENGINE_OFFER_TYPES:
            svc.generate(PROGRAM, t, actor="offer.engine", account_ids=made)
    return made


def report(s: Session) -> list[str]:
    from cms.services.ledger import LedgerService

    lines = []
    for mobile in [p[1] for p in OVERDUE] + [p[1] for p in WITH_OFFERS]:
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
        lines.append(line)
    return lines


def seed_test_customers(s: Session) -> dict[str, int]:
    client = s.scalar(select(Client))
    if not client or not s.get(Program, PROGRAM):
        return {"overdue": 0, "with_offers": 0}
    a = seed_overdue(s, client.client_id)
    s.flush()
    b = seed_offers(s, client.client_id)
    s.flush()
    return {"overdue": len(a), "with_offers": len(b)}


# ---------------------------------------------------------------- offers
def seed_engine_offers(s: Session) -> int:
    """Run the offer engine once if it never has, so Offers campaigns have customers to call.
    Only the demo test customers' offers may exist; anything beyond them means it has run."""
    from cms.core.errors import ApiError
    from cms.services.offers import OfferService

    test_ids = list(s.scalars(select(Customer.customer_id).where(
        Customer.customer_mobile_number.in_([p[1] for p in WITH_OFFERS]))))
    q = select(func.count(Offer.offer_id)).where(Offer.offer_type.in_(ENGINE_OFFER_TYPES))
    if test_ids:
        q = q.where(Offer.customer_id.not_in(test_ids))
    if s.scalar(q):
        return 0
    made = 0
    svc = OfferService(s)
    for program_id in s.scalars(select(Program.program_id)):
        for t in ENGINE_OFFER_TYPES:
            try:
                res = svc.generate(program_id, t, actor="offer.engine")
                made += int(res.get("generated") or res.get("created") or 0)
            except ApiError:
                continue                  # this program has no policy for this offer type
    s.flush()
    return made


# ---------------------------------------------------------------- agents and campaigns
def _fixture() -> dict[str, Any]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def seed_agents(s: Session, fixture: dict[str, Any]) -> dict[str, str]:
    """Create and publish the fixture's agents. Returns {(kind, name): agent_id} as 'KIND|name'."""
    from cms.models_collections import CvAgent, CvAgentVersion
    from cms.services.collections_voice import AgentStudioService

    if s.scalar(select(func.count(CvAgent.agent_id))):
        return {}
    studio = AgentStudioService(s)
    made: dict[str, str] = {}
    for spec in fixture.get("agents", []):
        d = studio.create({"kind": spec["kind"], "name": spec["name"], "description": spec.get("description"),
                           "template": spec["template"], "products": spec["products"],
                           "owner_team": spec.get("owner_team")}, ACTOR)
        agent_id = d["agent"]["agent_id"] if "agent" in d else d["agent_id"]
        v = s.scalar(select(CvAgentVersion).where(CvAgentVersion.agent_id == agent_id)
                     .order_by(CvAgentVersion.version_no.desc()))
        v.config = spec["config"]
        s.flush()
        studio.publish(v.version_id, ACTOR)
        made[f"{spec['kind']}|{spec['name']}"] = agent_id
    s.flush()
    return made


def seed_campaigns(s: Session, fixture: dict[str, Any], agents: dict[str, str]) -> list[str]:
    from cms.models_collections import CvCampaign
    from cms.services.collections_voice import CampaignService

    if s.scalar(select(func.count(CvCampaign.campaign_id))) or not agents:
        return []
    svc = CampaignService(s)
    today = clock.today()
    launched = []
    for spec in fixture.get("campaigns", []):
        agent_id = agents.get(f"{spec['kind']}|{spec['agent']}")
        if not agent_id or not s.get(Program, spec["program_id"]):
            continue
        data = {"kind": spec["kind"], "name": spec["name"], "description": spec.get("description"),
                "program_id": spec["program_id"], "objective": spec.get("objective"), "agent_id": agent_id,
                "priority": spec.get("priority") or "NORMAL",
                "start_date": today.isoformat(), "end_date": (today + timedelta(days=spec.get("days", 30))).isoformat(),
                "audience": spec.get("audience"), "strategy": spec.get("strategy")}
        if spec["kind"] == "OFFERS":
            data.update({"offer_type": spec["offer_type"], "offer_program": spec["offer_program"]})
        c = svc.create(data, ACTOR)
        svc.launch(c["campaign_id"], "NOW", None, True, ACTOR)
        launched.append(c["campaign_id"])
    s.flush()
    return launched


def ensure_voice_platform(session: Session) -> dict[str, Any]:
    """Each step runs in its own savepoint: one that fails is logged and skipped, never blocking boot."""
    out: dict[str, Any] = {}
    steps = [("test_customers", lambda: seed_test_customers(session)),
             ("engine_offers", lambda: seed_engine_offers(session))]
    for name, fn in steps:
        try:
            with session.begin_nested():
                out[name] = fn()
        except Exception:                                   # pragma: no cover - logged, boot continues
            logger.exception("voice platform seed step %s failed", name)
    agents: dict[str, str] = {}
    try:
        fixture = _fixture()
        with session.begin_nested():
            agents = seed_agents(session, fixture)
        out["agents"] = len(agents)
        with session.begin_nested():
            out["campaigns"] = len(seed_campaigns(session, fixture, agents))
    except Exception:                                       # pragma: no cover
        logger.exception("voice platform agent/campaign seed failed")
    return out


if __name__ == "__main__":
    from cms.core.db import init_db, session_scope

    init_db()
    with session_scope() as s:
        print(ensure_voice_platform(s))
        print("\n".join(report(s)))
