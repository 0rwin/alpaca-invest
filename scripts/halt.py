"""Emergency stop for the paper bot.

  python scripts/halt.py status
  python scripts/halt.py stop      block all new orders, starting now
  python scripts/halt.py clear     allow orders again (a person must type the answers)

"stop" doesn't cancel orders already at Alpaca. Cancel those on Alpaca's website.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from alpaca_investor.audit import AuditLog  # noqa: E402
from alpaca_investor.bot.practice import Paths, single_instance  # noqa: E402
from alpaca_investor.bot.trader import (  # noqa: E402
    mark_never_arrived, review_before_clearing, trip_halt)
from alpaca_investor.halt import HaltSwitch  # noqa: E402
from alpaca_investor.ledger import OrderLedger  # noqa: E402
from alpaca_investor.paper_setup import build_paper_transport, load_env_file  # noqa: E402

GATE_KEYS = ("TRADING_MODE", "ALPACA_BASE_URL", "SECURITIES_LENDING_ENABLED")


def clear(paths: Paths) -> int:
    if not sys.stdin.isatty():
        print("A person has to clear a halt. Run this in a terminal.")
        return 1
    if not HaltSwitch(paths.halt).active:
        print("Trading isn't halted.")
        return 0
    lock = single_instance()
    if lock is None:
        print("Stop the bot first (Ctrl+C in its terminal), then clear the halt.")
        return 1
    with lock:
        print(f"Halted because: {HaltSwitch(paths.halt).reason}")
        ledger = OrderLedger(paths.ledger)
        try:
            env = {k: os.environ[k] for k in GATE_KEYS if k in os.environ}
            transport = build_paper_transport({**env, **load_env_file(ROOT / ".env")})
            never_arrived, blocking = review_before_clearing(
                ledger, transport.get_order_by_client_order_id)
        except Exception as exc:
            print(f"Can't check the orders with Alpaca ({type(exc).__name__}). Still halted.")
            return 1
        if blocking:
            print(f"{len(blocking)} order(s) are partly filled or missing at Alpaca. Wait for them "
                  "to finish, or cancel them on Alpaca's website. Still halted.")
            return 1
        if never_arrived:
            print(f"Alpaca has no record of {len(never_arrived)} order(s) the bot tried to send. "
                  "Clearing marks them as never sent. Check Alpaca's order list first.")
        name = input("Your name: ").strip()
        note = input("What did you check? ").strip()
        if not name or not note or input('Type "clear" to allow orders again: ').strip() != "clear":
            print("Not cleared. Still halted.")
            return 1
        AuditLog(paths.audit).append("halt_cleared", {
            "operator": name, "note": note, "reason": HaltSwitch(paths.halt).reason,
            "marked_never_sent": never_arrived})
        mark_never_arrived(ledger, never_arrived)
        HaltSwitch(paths.halt).clear(operator=name, note=note)
    print("Halt cleared. Start the bot again when you're ready.")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Emergency stop for the paper bot.")
    parser.add_argument("action", choices=("status", "stop", "clear"))
    action = parser.parse_args(argv).action
    paths = Paths(ROOT / "runtime")
    paths.runtime.mkdir(exist_ok=True)
    if action == "clear":
        return clear(paths)
    if action == "stop":
        if not trip_halt(paths.halt, "STOPPED_BY_PERSON"):
            print("COULD NOT SAVE THE HALT. Stop the bot with Ctrl+C in its terminal.")
            return 1
        AuditLog(paths.audit).append("halt_requested", {"source": "scripts/halt.py"})
    halt = HaltSwitch(paths.halt)
    print(f"HALTED: {halt.reason}. No new orders." if halt.active else "Not halted.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
