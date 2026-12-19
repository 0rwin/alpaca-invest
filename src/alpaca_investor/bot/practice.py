"""Practice mode: make the day's decisions, run the risk engine, record, send nothing.

``ReadOnlyBroker`` copies only read methods from the transport, so nothing in
this package holds a way to submit, change or cancel an order.
"""
from __future__ import annotations

import json
import os
import time as _time
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_DOWN, ROUND_UP, Decimal
from pathlib import Path
from typing import Callable, Optional

from ..audit import AuditLog
from ..broker import client_order_id_for
from ..cli_transport import RECENT_ORDER_LIMIT
from ..halt import HaltSwitch
from ..ledger import OrderLedger
from ..models import OrderProposal, OrderType, PortfolioState, Side, SystemState, TimeInForce
from ..risk import evaluate_order
from . import snapshots as snap
from .settings import SETTINGS, BotSettings
from .strategy import BUY, NO_DATA, SELL, Signal, decide

CENT = Decimal("0.01")
MAX_CLOCK_DIFFERENCE = timedelta(seconds=30)
POLL_SECONDS = 60
RETRY_AFTER = timedelta(minutes=5)


class ReadOnlyBroker:
    READS = ("get_clock", "get_account", "list_positions", "list_open_orders",
             "list_recent_orders", "get_asset", "get_latest_quote", "get_bars")

    def __init__(self, transport):
        for name in self.READS:
            setattr(self, name, getattr(transport, name))


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _code(exc: Exception) -> str:
    return str(exc) if isinstance(exc, snap.BadReply) else type(exc).__name__


def _text(value: Optional[Decimal]) -> Optional[str]:
    return None if value is None else str(value.quantize(CENT))


@dataclass(frozen=True)
class Paths:
    runtime: Path

    @property
    def halt(self) -> Path:
        return self.runtime / "halt.json"

    @property
    def ledger(self) -> Path:
        return self.runtime / "ledger.json"

    @property
    def journal(self) -> Path:
        return self.runtime / "bot-practice.jsonl"

    @property
    def status(self) -> Path:
        return self.runtime / "bot-status.json"


def build_proposal(symbol: str, signal: Signal, quote, held: Decimal, today: date, now: datetime,
                   s: BotSettings) -> tuple[Optional[OrderProposal], Optional[str]]:
    """Fixed sizing: whole shares, up to the per-order limit. Never set by a model."""
    side = Side.BUY if signal.action == BUY else Side.SELL
    price = quote.ask if side is Side.BUY else quote.bid
    if price is None or price <= 0:
        return None, "NO_USABLE_QUOTE"
    limit = price.quantize(CENT, rounding=ROUND_UP if side is Side.BUY else ROUND_DOWN)
    room = s.limits.max_order_value / (limit * (1 + s.limits.cost_buffer))
    whole = room.to_integral_value(rounding=ROUND_DOWN)
    qty = whole if side is Side.BUY else min(whole, held)
    if qty <= 0:
        return None, "ONE_SHARE_IS_OVER_THE_ORDER_LIMIT"
    return OrderProposal(
        # The same day, symbol and side always give the same ID, so a restart can't double up.
        proposal_id=f"{s.limits.policy_version}:{today.isoformat()}:{symbol}:{side.value}",
        symbol=symbol, side=side, qty=qty, order_type=OrderType.LIMIT, limit_price=limit,
        time_in_force=TimeInForce.DAY, expires_at=now + s.proposal_life), None


def _assume_open(p: PortfolioState, o: OrderProposal) -> PortfolioState:
    """Count an earlier approval in this run as open, so limits apply to the run as a whole."""
    buys, sells = dict(p.open_buy_reserved_by_symbol), dict(p.open_sell_qty_by_symbol)
    reserved = p.open_buy_reserved
    if o.side is Side.BUY:
        cost = o.qty * o.limit_price
        buys[o.symbol] = buys.get(o.symbol, Decimal("0")) + cost
        reserved += cost
    else:
        sells[o.symbol] = sells.get(o.symbol, Decimal("0")) + o.qty
    return replace(p, open_buy_reserved=reserved, open_buy_reserved_by_symbol=buys,
                   open_sell_qty_by_symbol=sells,
                   orders_submitted_today=p.orders_submitted_today + 1)


def run_cycle(broker: ReadOnlyBroker, paths: Paths, settings: BotSettings = SETTINGS,
              now: Callable[[], datetime] = _utc_now) -> dict:
    """One full set of decisions. Any account-level problem means no decisions at all."""
    started = now()
    try:
        clock = broker.get_clock()
        market_now = snap.parse_time(clock.get("timestamp"))
        if abs(now() - market_now) > MAX_CLOCK_DIFFERENCE:
            raise snap.BadReply("COMPUTER_CLOCK_IS_OFF")
        today = market_now.date()
        read_at = now()
        raw_account, raw_positions = broker.get_account(), broker.list_positions()
        open_orders, all_orders = broker.list_open_orders(), broker.list_recent_orders()
        if len(all_orders) >= RECENT_ORDER_LIMIT:
            raise snap.BadReply("ORDER_HISTORY_TOO_LONG_TO_CHECK")
        ledger_ids = OrderLedger(paths.ledger).client_order_ids()
        held = snap.positions(raw_positions)
        book = snap.build_book(all_orders, today, market_now.tzinfo)
        problems = snap.reconciliation_problems(held, book, open_orders, all_orders, ledger_ids)
        account = snap.account_snapshot(raw_account, book, not problems, read_at)
        portfolio = snap.portfolio_state(held, book, open_orders, ledger_ids)
    except Exception as exc:
        return {"at": started.isoformat(), "market_date": None, "error": _code(exc),
                "account_problems": [], "decisions": []}

    rows: dict[str, dict] = {}
    signals: dict[str, Signal] = {}
    for symbol in settings.symbols:
        qty = held[symbol].qty if symbol in held else Decimal("0")
        try:
            bars = broker.get_bars(symbol, "1Day",
                                   (today - timedelta(days=settings.history_days)).isoformat())
            signal = decide(bars, qty, today, fast_days=settings.fast_days,
                            slow_days=settings.slow_days)
        except Exception as exc:
            signal = Signal(NO_DATA, _code(exc))
        signals[symbol] = signal
        rows[symbol] = {"symbol": symbol, "signal": signal.action, "reason": signal.reason,
                        "close": _text(signal.close), "average_50": _text(signal.fast),
                        "average_200": _text(signal.slow), "side": None, "qty": None,
                        "limit_price": None, "would_send": False, "failed_checks": []}

    # Sells first: reducing risk should never wait behind a new purchase.
    for wanted in (SELL, BUY):
        for symbol in (s for s in settings.symbols if signals[s].action == wanted):
            row = rows[symbol]
            try:
                asset, quote = broker.get_asset(symbol), broker.get_latest_quote(symbol)
                t = now()
                market = snap.market_snapshot(symbol, clock.get("is_open"), asset, quote, t,
                                              settings.limits.max_quote_age)
                owned = held[symbol].qty if symbol in held else Decimal("0")
                proposal, why_not = build_proposal(symbol, signals[symbol], market.quote, owned,
                                                   today, t, settings)
                if proposal is None:
                    row["failed_checks"] = [why_not]
                    continue
                halt = HaltSwitch(paths.halt)
                decision = evaluate_order(
                    proposal=proposal, client_order_id=client_order_id_for(proposal.proposal_id),
                    account=account, market=market, portfolio=portfolio, limits=settings.limits,
                    system=SystemState(kill_switch_active=False, halted=halt.active,
                                       halt_reason=halt.reason), now=t)
                row.update(side=proposal.side.value, qty=str(proposal.qty),
                           limit_price=str(proposal.limit_price), would_send=decision.approved,
                           failed_checks=list(decision.reasons))
                if decision.approved:
                    portfolio = _assume_open(portfolio, proposal)
            except Exception as exc:
                row["failed_checks"] = [_code(exc)]
    return {"at": started.isoformat(), "market_date": today.isoformat(), "error": None,
            "account_problems": problems, "decisions": list(rows.values())}


def is_due(clock: dict, last_run_date: Optional[str], s: BotSettings = SETTINGS) -> bool:
    """Once per trading day, from run_at until shortly before the close. All times are the broker's."""
    if clock.get("is_open") is not True:
        return False
    local, close = snap.parse_time(clock.get("timestamp")), snap.parse_time(clock.get("next_close"))
    return (local.date().isoformat() != last_run_date and local.time() >= s.run_at
            and close - local > s.stop_before_close)


class Bot:
    def __init__(self, broker: ReadOnlyBroker, paths: Paths, settings: BotSettings = SETTINGS,
                 now: Callable[[], datetime] = _utc_now, say: Callable[[str], None] = print):
        self._broker, self._paths, self._settings = broker, paths, settings
        self._now, self._say = now, say
        self._journal = AuditLog(paths.journal)
        self._last_report: Optional[dict] = None
        self._last_run_date: Optional[str] = None
        self._retry_at: Optional[datetime] = None
        self._note: Optional[str] = None
        if paths.status.exists():
            try:
                old = json.loads(paths.status.read_text(encoding="utf-8"))
                self._last_report, self._last_run_date = old["last_report"], old["last_run_date"]
            except (ValueError, KeyError, TypeError):
                pass  # practice only: the worst case is recording one day's decisions twice

    def _save(self, *, running: bool) -> None:
        tmp = self._paths.status.with_suffix(".tmp")
        tmp.write_text(json.dumps({"mode": "practice",
                                   "heartbeat": self._now().isoformat() if running else None,
                                   "last_run_date": self._last_run_date,
                                   "last_report": self._last_report}), encoding="utf-8")
        os.replace(tmp, self._paths.status)

    def _tell(self, note: str) -> None:
        if note != self._note:  # say each thing once, not every minute
            self._note = note
            self._say(note)

    def decide_now(self, *, scheduled: bool) -> dict:
        report = {**run_cycle(self._broker, self._paths, self._settings, self._now),
                  "scheduled": scheduled}
        self._journal.append("practice_run", report)
        self._last_report = report
        if scheduled and report["error"] is None:
            self._last_run_date = report["market_date"]
        self._save(running=scheduled)
        self._say(describe(report))
        return report

    def tick(self) -> None:
        try:
            due = is_due(self._broker.get_clock(), self._last_run_date, self._settings)
        except Exception as exc:
            self._tell(f"Can't read the market clock ({_code(exc)}). Trying again every minute.")
        else:
            if due and (self._retry_at is None or self._now() >= self._retry_at):
                report = self.decide_now(scheduled=True)
                self._retry_at = self._now() + RETRY_AFTER if report["error"] else None
                self._note = None
            elif not due:
                self._tell("Waiting for the next trading day's 10:00 AM New York run.")
        self._save(running=True)

    def run_forever(self, sleep: Callable[[float], None] = _time.sleep) -> None:
        try:
            while True:
                self.tick()
                sleep(POLL_SECONDS)
        finally:
            self._save(running=False)


def describe(report: dict) -> str:
    lines = [f"Practice run at {report['at']} (no orders sent)"]
    if report["error"]:
        return "\n".join([*lines, f"  No decisions: {report['error']}"])
    lines += [f"  Account problem: {p}" for p in report["account_problems"]]
    for d in report["decisions"]:
        line = (f"  {d['symbol']}: {d['signal']} ({d['reason']}), close {d['close']}, "
                f"50-day {d['average_50']}, 200-day {d['average_200']}")
        if d["side"]:
            line += f"\n      would {d['side']} {d['qty']} at {d['limit_price']}: "
            line += "all checks passed" if d["would_send"] else "blocked"
        if d["failed_checks"]:
            line += "\n      failed: " + ", ".join(d["failed_checks"])
        lines.append(line)
    return "\n".join(lines)
