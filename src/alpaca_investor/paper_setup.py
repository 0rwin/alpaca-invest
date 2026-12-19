"""Wire the Alpaca CLI transport from paper keys, plus a read-only connection check.

Usage:
    cp .env.example .env        # then paste your paper keys into .env
    python -m alpaca_investor.paper_setup --env-file .env

The check reads the account and market clock only. It never places, changes or
cancels an order. It prints no keys and no account number.

Only these names are read from the env file; anything else in it is refused,
so the file can't switch modes or point the CLI at a profile:
    ALPACA_PAPER_API_KEY, ALPACA_PAPER_SECRET_KEY, ALPACA_CLI_BIN
"""
from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path
from typing import Mapping, Optional

from .cli_transport import AlpacaCliTransport, CliError, CliRefused, PaperCredentials
from .config import StartupRefused, resolve_startup_config

ENV_FILE_KEYS = frozenset({"ALPACA_PAPER_API_KEY", "ALPACA_PAPER_SECRET_KEY", "ALPACA_CLI_BIN"})


def load_env_file(path: str | os.PathLike) -> dict[str, str]:
    """Parse KEY=VALUE lines. Refuses unknown keys. Never echoes values."""
    out: dict[str, str] = {}
    for n, raw in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        key, sep, value = line.partition("=")
        key = key.strip()
        if not sep:
            raise CliRefused(f"ENV_FILE_BAD_LINE: line {n}")
        if key not in ENV_FILE_KEYS:
            raise CliRefused(f"ENV_FILE_KEY_NOT_ALLOWED: {key}")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        out[key] = value
    return out


def resolve_cli_binary(env: Mapping[str, str]) -> str:
    """ALPACA_CLI_BIN if set, else `alpaca` found on PATH, made absolute."""
    configured = env.get("ALPACA_CLI_BIN", "")
    if configured:
        path = Path(configured).expanduser()
    else:
        found = shutil.which("alpaca")
        if not found:
            raise CliRefused("ALPACA_CLI_NOT_FOUND: install it or set ALPACA_CLI_BIN")
        path = Path(found)
    path = path.resolve()
    if not path.is_file():
        raise CliRefused("ALPACA_CLI_NOT_FOUND: install it or set ALPACA_CLI_BIN")
    return str(path)


def build_paper_transport(env: Mapping[str, str], **kwargs) -> AlpacaCliTransport:
    """The one place the app turns configuration into a broker transport."""
    config = resolve_startup_config(env)  # refuses anything but paper
    creds = PaperCredentials.from_env(env)
    return AlpacaCliTransport(config, creds, resolve_cli_binary(env), **kwargs)


def run_check(env: Mapping[str, str], out=sys.stdout, **kwargs) -> int:
    try:
        transport = build_paper_transport(env, **kwargs)
        account = transport.get_account()
        clock = transport.get_clock()
    except StartupRefused as exc:
        print(f"FAILED: startup refused: {', '.join(exc.reasons)}", file=out)
        return 1
    except CliRefused as exc:
        print(f"FAILED: {exc}", file=out)
        return 1
    except CliError as exc:
        hint = " (check the paper keys)" if exc.exit_code == 2 else ""
        print(f"FAILED: {exc}{hint}", file=out)
        return 1
    except Exception as exc:  # timeout, malformed output
        print(f"FAILED: {type(exc).__name__}", file=out)
        return 1

    # VERIFY_WITH_ALPACA_CURRENT_DOCS: account field names.
    fields = ("status", "currency", "cash", "buying_power", "multiplier", "shorting_enabled",
              "trading_blocked", "account_blocked")
    print("OK: connected to Alpaca paper trading through the CLI", file=out)
    for f in fields:
        print(f"  {f}: {account.get(f, '(not reported)')}", file=out)
    print(f"  market open now: {clock.get('is_open', '(not reported)')}", file=out)
    print("No orders were placed.", file=out)
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only check of the Alpaca paper connection.")
    parser.add_argument("--env-file", help="file with ALPACA_PAPER_API_KEY / _SECRET_KEY")
    args = parser.parse_args(argv)
    env = {k: v for k, v in os.environ.items() if k in ENV_FILE_KEYS or k in
           ("TRADING_MODE", "ALPACA_BASE_URL", "SECURITIES_LENDING_ENABLED")}
    if args.env_file:
        try:
            env.update(load_env_file(args.env_file))
        except (OSError, CliRefused) as exc:
            print(f"FAILED: {exc}")
            return 1
    return run_check(env)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
