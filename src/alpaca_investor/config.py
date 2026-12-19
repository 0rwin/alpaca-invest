"""Startup mode gate (CLAUDE.md §2.1, §2.2, §5, §10).

This build has no live activation path at all. `TRADING_MODE=live` is always
refused. Adding live support is a human-reviewed change (CLAUDE.md §14.3).
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Mapping

# VERIFY_WITH_ALPACA_CURRENT_DOCS: paper trading REST base URL.
PAPER_BASE_URL = "https://paper-api.alpaca.markets"


class TradingMode(Enum):
    PAPER = "paper"
    LIVE = "live"


class StartupRefused(Exception):
    def __init__(self, reasons: tuple[str, ...]):
        self.reasons = reasons
        super().__init__("startup refused: " + ", ".join(reasons))


@dataclass(frozen=True)
class StartupConfig:
    mode: TradingMode
    broker_base_url: str
    securities_lending_enabled: bool = False


def resolve_startup_config(env: Mapping[str, str]) -> StartupConfig:
    """Return a paper config or raise StartupRefused listing every failed check.

    Unset TRADING_MODE means paper (the required default). Any value other than
    the exact string "paper" is refused.
    """
    reasons: list[str] = []

    raw_mode = env.get("TRADING_MODE")
    if raw_mode is None or raw_mode == "" or raw_mode == "paper":
        pass
    elif raw_mode.strip().lower() == "live":
        reasons.append("LIVE_MODE_LOCKED")
    else:
        reasons.append("UNRECOGNISED_TRADING_MODE")

    base_url = env.get("ALPACA_BASE_URL") or PAPER_BASE_URL
    if base_url.rstrip("/") != PAPER_BASE_URL:
        reasons.append("NON_PAPER_BROKER_URL")

    lending = env.get("SECURITIES_LENDING_ENABLED")
    if lending not in (None, "", "false"):
        reasons.append("SECURITIES_LENDING_MUST_BE_DISABLED")

    if reasons:
        raise StartupRefused(tuple(reasons))
    return StartupConfig(
        mode=TradingMode.PAPER,
        broker_base_url=PAPER_BASE_URL,
        securities_lending_enabled=False,
    )
