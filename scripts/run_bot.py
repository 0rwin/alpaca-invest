"""Run the paper bot in practice mode. It records decisions and never sends an order.

  python scripts/run_bot.py          decide once each trading day at 10:00 AM New York time
  python scripts/run_bot.py --once   decide right now, then exit

Ctrl+C stops it. There is no option that makes it send orders.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from alpaca_investor.bot.practice import Bot, Paths, ReadOnlyBroker  # noqa: E402
from alpaca_investor.config import StartupRefused  # noqa: E402
from alpaca_investor.paper_setup import build_paper_transport, load_env_file  # noqa: E402

GATE_KEYS = ("TRADING_MODE", "ALPACA_BASE_URL", "SECURITIES_LENDING_ENABLED")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Paper bot, practice mode: sends no orders.")
    parser.add_argument("--once", action="store_true", help="decide right now, then exit")
    args = parser.parse_args(argv)
    env = {k: os.environ[k] for k in GATE_KEYS if k in os.environ}
    try:
        env.update(load_env_file(ROOT / ".env"))
        broker = ReadOnlyBroker(build_paper_transport(env))  # runs the mode gate
    except StartupRefused as exc:
        print("The bot will not start. The mode gate refused: " + ", ".join(exc.reasons))
        return 1
    except Exception as exc:
        print(f"The bot could not start: {type(exc).__name__}")
        return 1
    paths = Paths(ROOT / "runtime")
    paths.runtime.mkdir(exist_ok=True)
    bot = Bot(broker, paths, say=lambda text: print(text, flush=True))
    if args.once:
        return 1 if bot.decide_now(scheduled=False)["error"] else 0
    print("Paper bot running in PRACTICE mode. It sends no orders. Press Ctrl+C to stop.", flush=True)
    try:
        bot.run_forever()
    except KeyboardInterrupt:
        print("Stopped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
