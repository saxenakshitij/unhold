"""Try the whole voice path from a terminal: a text conversation over the voice WebSocket.

NOT part of the test suite. It connects to a RUNNING server (``make run``, or
``uvicorn app:app --port 8010``) as a browser would with ``stt=browser``: it sends the
utterances as text, prints what the server sends back (ready, transcript, filler, reply, audio
frames, silence, closed), and hangs up.

    .venv/bin/python scripts/voice_ws_demo.py                       # a demo customer, default chat
    .venv/bin/python scripts/voice_ws_demo.py --say "hello" --say "what is my total amount due"
    .venv/bin/python scripts/voice_ws_demo.py --language hi-IN --say "मेरा कुल बकाया कितना है"
    .venv/bin/python scripts/voice_ws_demo.py --tts server          # also count the audio frames
    .venv/bin/python scripts/voice_ws_demo.py --url ws://host:8010 --account acc_123 --actor ops.one

The default conversation asks for the balance and then verifies with the demo customer's date of
birth (read from the local database; synthetic data, masked in what is printed). A real model
(GEMINI_API_KEY) must be configured on the server. If CMS_ACTOR_SECRET is set in the environment
the actor signature is added.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import hmac
import json
import os
import sys
import time
from pathlib import Path
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

try:
    from websockets.asyncio.client import connect
except ImportError:                                          # pragma: no cover
    raise SystemExit("needs the 'websockets' package (it comes with uvicorn[standard])")

from cms.core.pii import mask_text  # noqa: E402

PATH = "/api/cms/v1/unhold/voice"


def demo_customer() -> dict[str, str] | None:
    """An account and the date of birth of its customer, from the local demo database."""
    try:
        from sqlalchemy import select

        from cms.core.db import session_scope
        from cms.models import Account, Customer

        with session_scope() as db:
            for account, customer in db.execute(
                    select(Account, Customer).join(Customer, Customer.customer_id == Account.customer_id)
                    .where(Customer.customer_dob.is_not(None)).limit(1)):
                return {"account_id": account.account_id, "dob": customer.customer_dob.isoformat()}
    except Exception:
        return None
    return None


def show(frame: dict) -> None:
    kind = frame.get("type")
    detail = {k: v for k, v in frame.items() if k != "type"}
    if "text" in detail:
        detail["text"] = mask_text(str(detail["text"]))
    print(f"  <- {kind:11} {json.dumps(detail, ensure_ascii=False)[:300]}")


async def converse(args: argparse.Namespace, account_id: str, utterances: list[str]) -> None:
    params = {"account_id": account_id, "stt": "browser", "tts": args.tts, "actor": args.actor}
    if args.language:
        params["language"] = args.language
    secret = os.getenv("CMS_ACTOR_SECRET")
    if secret:
        params["sig"] = hmac.new(secret.encode(), args.actor.encode(), hashlib.sha256).hexdigest()
    target = f"{args.url.rstrip('/')}{PATH}?{urlencode(params)}"
    print(f"connecting to {args.url.rstrip('/')}{PATH}  (account {account_id}, tts={args.tts})")
    async with connect(target, max_size=None) as ws:
        audio = {"frames": 0, "bytes": 0}

        async def read_until(*kinds: str, timeout: float = 60.0) -> dict:
            end = time.monotonic() + timeout
            while True:
                raw = await asyncio.wait_for(ws.recv(), max(0.1, end - time.monotonic()))
                if isinstance(raw, bytes):
                    audio["frames"] += 1
                    audio["bytes"] += len(raw)
                    continue
                frame = json.loads(raw)
                show(frame)
                if frame["type"] in kinds:
                    return frame

        await read_until("ready")
        for text in utterances:
            print(f"-> caller: {mask_text(text)}")
            started = time.monotonic()
            await ws.send(json.dumps({"type": "utterance", "text": text, "confidence": 0.95,
                                      "language": args.language or "en-IN"}, ensure_ascii=False))
            frame = await read_until("reply", "error", "closed")
            print(f"   ({time.monotonic() - started:.1f}s round trip)")
            if frame["type"] != "reply":
                break
        if args.tts == "server":
            await asyncio.sleep(0.5)
            try:
                await read_until("audio_end", timeout=2)
            except (asyncio.TimeoutError, Exception):
                pass
            print(f"audio: {audio['frames']} binary frames, {audio['bytes']} bytes (PCM16 24 kHz)")
        await ws.send(json.dumps({"type": "end"}))
        try:
            await read_until("closed", timeout=5)
        except (asyncio.TimeoutError, Exception):
            pass


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", default="ws://127.0.0.1:8010", help="server, ws:// or wss://")
    parser.add_argument("--account", help="account id (default: a demo customer from the local database)")
    parser.add_argument("--actor", default="ops.one")
    parser.add_argument("--language", choices=["en-IN", "hi-IN", "hinglish"])
    parser.add_argument("--tts", choices=["browser", "server"], default="browser")
    parser.add_argument("--say", action="append", help="an utterance (repeat for several)")
    args = parser.parse_args()
    demo = demo_customer()
    account_id = args.account or (demo or {}).get("account_id")
    if not account_id:
        raise SystemExit("pass --account (no demo database found)")
    utterances = args.say or ["hello", "how much is my total amount due?"] + (
        [f"my date of birth is {demo['dob']}"] if demo and not args.account else [])
    asyncio.run(converse(args, account_id, utterances))


if __name__ == "__main__":
    main()
