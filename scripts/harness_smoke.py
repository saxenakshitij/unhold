"""Live smoke test of the voice harness against the real Gemini model.

NOT part of the test suite (it needs a key and spends a little money, a few cents).

    .venv/bin/python scripts/harness_smoke.py            # all scenarios
    .venv/bin/python scripts/harness_smoke.py --only 2   # one scenario
    .venv/bin/python scripts/harness_smoke.py --check    # just check the model name

Needs the demo database seeded (``make reset``) and ``GEMINI_API_KEY`` in ``.env``.

What it does:
1. checks that the configured model name exists for your key;
2. plays a caller through five short conversations, using the synthetic details of a demo
   customer (read from the database), and prints each turn's reply, state, route, tools,
   real token counts and estimated cost.

It reads the caller's date of birth from the demo database to type it as the "caller". That
is synthetic data; it is masked in what this script prints.
"""
from __future__ import annotations

import argparse
import asyncio
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from sqlalchemy import select  # noqa: E402

from agents.config import ADK_TEXT_MODEL, has_gemini_api_key  # noqa: E402
from cms.core.db import session_scope  # noqa: E402
from cms.core.pii import mask_text  # noqa: E402
from cms.models import Account, Card, Customer  # noqa: E402


def find_caller() -> dict[str, str]:
    """A demo customer with a date of birth, a card and a mobile, as plain strings."""
    with session_scope() as db:
        for account in db.scalars(select(Account).order_by(Account.created_at)):
            customer = db.get(Customer, account.customer_id)
            card = db.scalar(select(Card).where(Card.account_id == account.account_id))
            if customer and customer.customer_dob and card:
                return {"account_id": account.account_id, "name": customer.customer_first_name,
                        "dob": customer.customer_dob.isoformat(),
                        "mobile_last4": re.sub(r"\D", "", customer.customer_mobile_number)[-4:],
                        "card_last4": card.card_last_four_digits}
    sys.exit("No demo customer with a date of birth and a card. Run: make reset")


def check_model() -> bool:
    from google import genai

    client = genai.Client()
    try:
        client.models.get(model=ADK_TEXT_MODEL)
        print(f"model OK: {ADK_TEXT_MODEL}")
        return True
    except Exception as exc:  # noqa: BLE001 - any failure means the name is not usable
        print(f"model NOT usable: {ADK_TEXT_MODEL} ({type(exc).__name__}: {str(exc)[:160]})")
        try:
            names = [m.name for m in client.models.list() if "flash" in (m.name or "")]
            print("available flash models:", ", ".join(sorted(names)[:12]) or "(none listed)")
        except Exception:  # noqa: BLE001
            print("could not list models either; check the key and its project")
        print("Set ADK_TEXT_MODEL in .env to one of the names above, then run this again.")
        return False


def scenarios(c: dict[str, str]) -> list[tuple[str, list[str]]]:
    details = f"my date of birth is {c['dob']} and the last four digits of my mobile are {c['mobile_last4']}"
    return [
        ("1. balance question: asked to verify first, then answered",
         ["Hi, how much do I owe this month?", details]),
        ("2. lost card: verify with the mobile, block it, confirm",
         ["I lost my card, please block it", details,
          f"it is the card ending {c['card_last4']}", "yes please go ahead"]),
        ("3. a fee waiver: policy decides, caller changes their mind",
         [f"Hello, {details}. I want a late fee waived", "the annual fee", "no, forget it"]),
        ("4. topic switch in the middle of a task",
         [f"Hi, {details}. I want to raise my credit limit", "what is my minimum due by the way?"]),
        ("5. Hinglish",
         [f"Namaste, mujhe apna card block karna hai. {details}", f"card jiske last four {c['card_last4']} hain",
          "haan, kar do"]),
    ]


async def play(caller: dict[str, str], title: str, lines: list[str], totals: dict[str, int]) -> None:
    from agents.harness.orchestrator import run_turn

    print(f"\n=== {title}")
    session_id = None
    for line in lines:
        result = await run_turn(caller["account_id"], line, session_id=session_id)
        session_id = result.session_id
        tools = ", ".join(f"{t['tool']}:{t['status']}" for t in result.tool_traces) or "-"
        print(f"\ncaller : {mask_text(line)}")
        print(f"agent  : {result.reply}")
        print(f"         state={result.state} route={result.route} lang={result.language} "
              f"tools=[{tools}]")
        print(f"         tokens {result.input_tokens} in / {result.output_tokens} out, "
              f"about ${result.cost_usd_micros / 1e6:.5f}, {result.latency_ms} ms"
              + (f", warnings: {'; '.join(result.warnings)}" if result.warnings else ""))
        totals["in"] += result.input_tokens
        totals["out"] += result.output_tokens
        totals["micros"] += result.cost_usd_micros
        totals["turns"] += 1
        totals["ms"] += result.latency_ms
        if result.state in ("COMPLETED", "ESCALATED"):
            break


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--only", type=int, help="run one scenario (1-5)")
    parser.add_argument("--check", action="store_true", help="only check the model name")
    args = parser.parse_args()

    if not has_gemini_api_key():
        print("No GEMINI_API_KEY found. Put it in .env as GEMINI_API_KEY=... and run again.\n"
              "(The key is only read from .env; this script never prints it.)")
        return 2
    if not check_model():
        return 3
    if args.check:
        return 0

    caller = find_caller()
    print(f"caller: demo customer {caller['name']} (synthetic data), account {caller['account_id']}")
    chosen = scenarios(caller)
    if args.only:
        chosen = [chosen[args.only - 1]]
    totals = {"in": 0, "out": 0, "micros": 0, "turns": 0, "ms": 0}
    for title, lines in chosen:
        asyncio.run(play(caller, title, lines, totals))
    turns = max(1, totals["turns"])
    print(f"\n--- {totals['turns']} turns: {totals['in']} input and {totals['out']} output tokens, "
          f"about ${totals['micros'] / 1e6:.4f} in total (an estimate; check your billing), "
          f"{totals['ms'] // turns} ms per turn on average")
    return 0


if __name__ == "__main__":
    sys.exit(main())
