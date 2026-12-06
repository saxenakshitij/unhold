import os
import tempfile

os.environ["CMS_DATABASE_URL"] = f"sqlite:///{tempfile.mkdtemp()}/test.db"
os.environ["CMS_ENV"] = "test"
# the tests cover the verified path whatever a local .env says; the off mode is tested by patching
os.environ["CMS_REQUIRE_CALLER_VERIFICATION"] = "1"
# Prevent unit tests from hitting live Gemini APIs via local .env
os.environ["GEMINI_API_KEY"] = ""
os.environ["GOOGLE_API_KEY"] = ""

import pytest  # noqa: E402

from cms.core.db import reset_db, session_scope  # noqa: E402
from cms.seed import PROGRAM_CC, PROGRAM_CL, seed_catalog  # noqa: E402


@pytest.fixture()
def db_ready():
    reset_db()
    with session_scope() as session:
        seed_catalog(session)
    return True


@pytest.fixture()
def session(db_ready):
    with session_scope() as s:
        yield s


@pytest.fixture()
def account(session):
    """A relationship, a customer in the card program, an account and a card."""
    from datetime import date

    from cms.core.ids import new
    from cms.models import AccountFormFactor, Card, Client
    from cms.services.accounts import AccountService
    from cms.services.customers import CustomerService

    client = session.query(Client).one()
    service = CustomerService(session)
    relationship = service.create_relationship(
        client_id=client.client_id, full_name="Test User", mobile="9999999999")
    customer = service.open_customer(
        relationship_id=relationship.relationship_id, program_id=PROGRAM_CC,
        first_name="Test", last_name="User", mobile="9999999999")
    acc = AccountService(session).create(
        customer_id=customer.customer_id, program_id=PROGRAM_CC,
        allocated_limit_paise=10_000_000, cash_limit_paise=2_000_000,
        open_date=__import__("datetime").date.today() - __import__("datetime").timedelta(days=180))
    card = Card(card_id=new("card"), account_id=acc.account_id,
                program_id=PROGRAM_CC, card_network="VISA",
                card_category="VIRTUAL", card_status="ACTIVATED",
                card_last_four_digits="4242", card_expiry_date=date(2030, 12, 31),
                card_customer_name="TEST USER")
    session.add(card)
    session.add(AccountFormFactor(account_form_factor_id=new("form_factor"),
                                  account_id=acc.account_id,
                                  account_form_factor_type="CARD",
                                  account_form_factor_entity_id=card.card_id))
    session.flush()
    return {"customer": customer, "account": acc, "card": card,
            "relationship": relationship}


@pytest.fixture()
def cycle_date(session):
    """Pick a real date from the program's published statement calendar."""
    from datetime import date, timedelta

    from cms.services.cycles import CycleService

    def pick(days_ago: int, program_id: str = PROGRAM_CC) -> date:
        """The latest published cycle date on or before ``days_ago``."""
        dates = CycleService(session).cycle_dates(program_id)
        target = date.today() - timedelta(days=days_ago)
        eligible = [d for d in dates if d <= target]
        assert eligible, f"no configured cycle date on or before {target}"
        return eligible[-1]

    return pick


@pytest.fixture()
def client(db_ready):
    from fastapi.testclient import TestClient

    from app import app

    with TestClient(app) as c:
        yield c


@pytest.fixture()
def programs():
    return {"card": PROGRAM_CC, "line": PROGRAM_CL}


@pytest.fixture()
def outbound_agent():
    """Run the tool functions the way the outbound campaign agents do (legacy mode, which
    the checkpoint allows only for those four agents)."""
    from agents.tools import CURRENT_AGENT_CODE

    token = CURRENT_AGENT_CODE.set("outbound.predue")
    yield "outbound.predue"
    CURRENT_AGENT_CODE.reset(token)


@pytest.fixture()
def scripted_engine():
    """The model the HTTP routes and the harness use, scripted: inbound calls run on the voice
    harness, which needs a model. Queue scripts with ``engine.add(...)``; a model call nobody
    scripted fails the test, so ``engine.calls == []`` proves a turn ran without a model."""
    from agents.harness.llm import ScriptedEngine, set_engine

    engine = ScriptedEngine()
    set_engine(engine)
    yield engine
    set_engine(None)


@pytest.fixture()
def voice_world(session, account):
    """The test account on the voice harness: date of birth set (to verify with), the voice
    roster seeded, committed. Returns a ``harness_support.World``."""
    from datetime import date

    from cms.seed import seed_voice_platform
    from cms.tests.harness_support import World

    account["customer"].customer_dob = date(1990, 4, 12)
    seed_voice_platform(session)
    session.commit()
    return World(acc=account["account"].account_id, customer=account["customer"].customer_id,
                 card_id=account["card"].card_id)


@pytest.fixture()
def verification_off():
    """``CMS_REQUIRE_CALLER_VERIFICATION=0`` for one test: nobody is asked to identify themselves.
    Settings is frozen and read at call time, so the field is patched and restored."""
    from cms.core.config import settings

    object.__setattr__(settings, "require_caller_verification", False)
    yield
    object.__setattr__(settings, "require_caller_verification", True)
