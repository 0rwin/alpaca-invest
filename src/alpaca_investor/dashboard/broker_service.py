"""Alpaca service for the dashboard. This is the only dashboard process with the paper keys.

So far it can only read. Responses are built from explicit field lists, so
account IDs and new broker fields never reach the browser.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Callable, Mapping, Optional

from ..broker import CLIENT_ORDER_ID_PREFIX, BrokerTimeout
from ..cli_transport import (
    RECENT_ORDER_LIMIT, CliAuthError, CliError, CliMalformedOutput, CliRefused)
from ..config import StartupRefused
from ..halt import HaltSwitch
from ..paper_setup import build_paper_transport, load_env_file
from .local_http import ApiError, Route, make_server

PORT = 8765
BOT_ALIVE_SECONDS = 150  # the bot writes a heartbeat every minute
CACHE_SECONDS = 2.0  # several open tabs share one CLI call
GATE_KEYS = ("TRADING_MODE", "ALPACA_BASE_URL", "SECURITIES_LENDING_ENABLED")

# VERIFY_WITH_ALPACA_CURRENT_DOCS: field names. A missing field is sent as null (unknown).
ACCOUNT_FIELDS = ("status", "currency", "cash", "equity", "last_equity", "buying_power",
                  "multiplier", "shorting_enabled", "trading_blocked", "account_blocked")
CLOCK_FIELDS = ("is_open", "timestamp", "next_open", "next_close")
POSITION_FIELDS = ("symbol", "side", "qty", "avg_entry_price", "current_price",
                   "market_value", "unrealized_pl")
ORDER_FIELDS = ("symbol", "side", "type", "time_in_force", "qty", "notional", "filled_qty",
                "filled_avg_price", "limit_price", "status", "submitted_at")
OPEN_ORDER_LIMIT = 500  # what list_open_orders asks for


def _pick(row, fields) -> dict:
    if not isinstance(row, dict):
        raise CliMalformedOutput("reply was not an object")
    return {f: row.get(f) for f in fields}


def _dec(value) -> Optional[Decimal]:
    try:
        d = Decimal(str(value))
    except InvalidOperation:
        return None
    return d if d.is_finite() else None


def day_pl(account: Mapping) -> dict:
    """Equity now minus equity at the last close. Null when either is unknown."""
    equity, last = _dec(account.get("equity")), _dec(account.get("last_equity"))
    if equity is None or last is None:
        return {"amount": None, "percent": None}
    change = equity - last
    percent = (change / last * 100).quantize(Decimal("0.01")) if last > 0 else None
    return {"amount": str(change), "percent": None if percent is None else str(percent)}


def account_warnings(account: Mapping) -> list[str]:
    """Where the account differs from CLAUDE.md §3. Unknown counts as a warning."""
    out = []
    if account.get("status") != "ACTIVE":
        out.append("ACCOUNT_NOT_ACTIVE")
    if _dec(account.get("multiplier")) != 1:
        out.append("MARGIN_NOT_CONFIRMED_OFF")
    if account.get("shorting_enabled") is not False:
        out.append("SHORTING_NOT_CONFIRMED_OFF")
    if account.get("trading_blocked") is not False or account.get("account_blocked") is not False:
        out.append("BLOCKED_STATUS_NOT_CONFIRMED_CLEAR")
    return out


def _total(rows: list[dict], field: str) -> Optional[str]:
    """Sum of one field, or None if any row's value is unknown."""
    values = [_dec(r[field]) for r in rows]
    return None if None in values else str(sum(values, Decimal("0")))


def positions_view(raw) -> dict:
    if not isinstance(raw, list):
        raise CliMalformedOutput("positions reply was not a list")
    rows = []
    for item in raw:
        row = _pick(item, POSITION_FIELDS)
        if not isinstance(row["symbol"], str) or not row["symbol"]:
            raise CliMalformedOutput("position without a symbol")
        qty, avg, pl = (_dec(row[f]) for f in ("qty", "avg_entry_price", "unrealized_pl"))
        cost = None if qty is None or avg is None else abs(qty * avg)
        percent = (pl / cost * 100).quantize(Decimal("0.01")) if cost and pl is not None else None
        rows.append({**row, "unrealized_percent": None if percent is None else str(percent)})
    return {"rows": rows, "total_market_value": _total(rows, "market_value"),
            "total_unrealized_pl": _total(rows, "unrealized_pl")}


def orders_view(raw, limit: int) -> dict:
    if not isinstance(raw, list):
        raise CliMalformedOutput("orders reply was not a list")
    rows = []
    for item in raw:
        row = _pick(item, ORDER_FIELDS)
        if not all(isinstance(row[f], str) and row[f] for f in ("symbol", "status")):
            raise CliMalformedOutput("order without a symbol or status")
        cid = item.get("client_order_id")
        row["placed_here"] = (cid.startswith(CLIENT_ORDER_ID_PREFIX) if isinstance(cid, str)
                              else None)
        rows.append(row)
    return {"rows": rows, "may_have_more": len(rows) >= limit}


def _attempt(fn: Callable[[], dict]) -> dict:
    """Run one read. Failures become a short code; raw broker text is never passed on."""
    try:
        return {"data": fn(), "error": None}
    except BrokerTimeout:
        code = "ALPACA_TIMEOUT"
    except CliAuthError:
        code = "ALPACA_REJECTED_KEYS"
    except CliError as exc:
        code = "ALPACA_ERROR" if exc.http_status else "ALPACA_UNREACHABLE"
    except Exception:
        code = "ALPACA_UNEXPECTED_REPLY"
    return {"data": None, "error": code}


class _Cache:
    """Keeps one result briefly; callers that arrive together wait for the same read."""

    def __init__(self, fn: Callable[[], dict], clock: Callable[[], float] = time.monotonic):
        self._fn, self._clock, self._lock = fn, clock, threading.Lock()
        self._value: Optional[dict] = None
        self._at = 0.0

    def get(self) -> dict:
        with self._lock:
            if self._value is None or self._clock() - self._at >= CACHE_SECONDS:
                self._value, self._at = self._fn(), self._clock()
            return self._value


def make_routes(transport, halt_path: Path,
                clock: Callable[[], float] = time.monotonic) -> dict[tuple[str, str], Route]:
    get_account, get_clock = transport.get_account, transport.get_clock
    list_positions = transport.list_positions
    list_open, list_recent = transport.list_open_orders, transport.list_recent_orders

    def read_account() -> dict:
        a = _pick(get_account(), ACCOUNT_FIELDS)
        return {**a, "day_pl": day_pl(a), "warnings": account_warnings(a)}

    def read_overview() -> dict:
        with ThreadPoolExecutor(max_workers=2) as pool:
            account = pool.submit(_attempt, read_account)
            market = pool.submit(_attempt, lambda: _pick(get_clock(), CLOCK_FIELDS))
        return {"account": account.result(), "market": market.result(),
                "fetched_at": datetime.now(timezone.utc).isoformat()}

    def read_positions() -> dict:
        return {"positions": _attempt(lambda: positions_view(list_positions())),
                "fetched_at": datetime.now(timezone.utc).isoformat()}

    overview, positions = _Cache(read_overview, clock), _Cache(read_positions, clock)

    def read_orders(fn, limit: int) -> Callable[[], dict]:
        return lambda: {"orders": _attempt(lambda: orders_view(fn(), limit)),
                        "fetched_at": datetime.now(timezone.utc).isoformat()}

    order_lists = {"open": _Cache(read_orders(list_open, OPEN_ORDER_LIMIT), clock),
                   "all": _Cache(read_orders(list_recent, RECENT_ORDER_LIMIT), clock)}

    def orders(q, _b) -> dict:
        wanted = order_lists.get(q.get("status", ""))
        if wanted is None:
            raise ApiError(400, "INVALID_ORDER_STATUS")
        return wanted.get()

    def system(_q, _b) -> dict:
        halt = HaltSwitch(halt_path)  # read fresh: another program may have changed it
        return {"mode": "paper", "halted": halt.active, "halt_reason": halt.reason}

    def bot(_q, _b) -> dict:
        path = halt_path.parent / "bot-status.json"
        if not path.exists():
            return {"running": False, "status": None, "error": None}
        try:
            status = json.loads(path.read_text(encoding="utf-8"))
            beat = status["heartbeat"]  # null once the bot has stopped
            alive = beat is not None and abs((datetime.now(timezone.utc) - datetime.fromisoformat(
                beat)).total_seconds()) < BOT_ALIVE_SECONDS
        except (OSError, ValueError, KeyError, TypeError):
            return {"running": False, "status": None, "error": "BOT_STATUS_UNREADABLE"}
        return {"running": alive, "status": status, "error": None}

    return {("GET", "/api/broker/overview"): lambda q, b: overview.get(),
            ("GET", "/api/broker/positions"): lambda q, b: positions.get(),
            ("GET", "/api/broker/orders"): orders,
            ("GET", "/api/broker/bot"): bot,
            ("GET", "/api/broker/system"): system}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Alpaca paper service for the dashboard.")
    parser.add_argument("--env-file", required=True)
    parser.add_argument("--runtime-dir", required=True, type=Path)
    args = parser.parse_args(argv)
    env = {k: os.environ[k] for k in GATE_KEYS if k in os.environ}
    try:
        env.update(load_env_file(args.env_file))
        transport = build_paper_transport(env)  # runs the mode gate
        server = make_server(PORT, make_routes(transport, args.runtime_dir / "halt.json"))
    except (StartupRefused, CliRefused) as exc:
        print(f"Alpaca service refused to start: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"Alpaca service failed to start: {type(exc).__name__}", file=sys.stderr)
        return 1
    print(f"Alpaca service ready (paper) on 127.0.0.1:{PORT}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
