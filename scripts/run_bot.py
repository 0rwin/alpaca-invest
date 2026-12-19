"""Run the paper bot. By default it practices: it records decisions and sends no orders.

  python scripts/run_bot.py          decide once each trading day at 10:00 AM New York time
  python scripts/run_bot.py --once   decide right now, then exit

Ctrl+C stops it. --send-orders makes it send paper orders, but is refused while
orders_enabled is False in src/alpaca_investor/bot/settings.py.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from alpaca_investor.bot.practice import (  # noqa: E402
    Bot, Paths, ReadOnlyBroker, single_instance)
from alpaca_investor.bot.settings import SETTINGS  # noqa: E402
from alpaca_investor.bot.trader import OrderSender  # noqa: E402
from alpaca_investor.config import StartupRefused, resolve_startup_config  # noqa: E402
from alpaca_investor.paper_setup import build_paper_transport, load_env_file  # noqa: E402

GATE_KEYS = ("TRADING_MODE", "ALPACA_BASE_URL", "SECURITIES_LENDING_ENABLED")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Paper bot. Practices unless told otherwise.")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--once", action="store_true", help="practice right now, then exit")
    group.add_argument("--send-orders", action="store_true", help="send paper orders (switched off)")
    args = parser.parse_args(argv)
    if args.send_orders and SETTINGS.orders_enabled is not True:
        print("Order sending is switched off in bot/settings.py. Nothing was started.")
        return 1
    lock = single_instance()
    if lock is None:
        print("The bot is already running in another terminal.")
        return 1
    with lock:
        return run(args)


def run(args) -> int:
    paths = Paths(ROOT / "runtime")
    paths.runtime.mkdir(exist_ok=True)
    env = {k: os.environ[k] for k in GATE_KEYS if k in os.environ}
    try:
        env.update(load_env_file(ROOT / ".env"))
        transport = build_paper_transport(env)  # runs the mode gate
        sender = OrderSender(resolve_startup_config(env), transport, paths) if args.send_orders else None
    except StartupRefused as exc:
        print("The bot will not start. The mode gate refused: " + ", ".join(exc.reasons))
        return 1
    except Exception as exc:
        print(f"The bot could not start: {type(exc).__name__}")
        return 1
    bot = Bot(ReadOnlyBroker(transport), paths, say=lambda text: print(text, flush=True),
              sender=sender)
    if args.once:
        return 1 if bot.decide_now(scheduled=False)["error"] else 0
    print("Paper bot SENDING PAPER ORDERS. Press Ctrl+C to stop." if sender else
          "Paper bot running in PRACTICE mode. It sends no orders. Press Ctrl+C to stop.", flush=True)
    try:
        bot.run_forever()
    except KeyboardInterrupt:
        print("Stopped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
