"""The trading rule: pure functions over finished daily bars. No I/O, no model calls.

Buy  when not holding, the last close is above its 50-day average, and the
     50-day average is above the 200-day average.
Sell when holding and the last close is below its 50-day average.
This is a simple rule for testing the bot. It can lose money.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Optional, Sequence

BUY, SELL, HOLD, NO_DATA = "BUY", "SELL", "HOLD", "NO_DATA"
MAX_BAR_AGE = timedelta(days=5)  # covers a long holiday weekend


@dataclass(frozen=True)
class Signal:
    action: str
    reason: str
    close: Optional[Decimal] = None
    fast: Optional[Decimal] = None
    slow: Optional[Decimal] = None


def finished_closes(bars: Sequence[dict], today: date) -> list[tuple[date, Decimal]]:
    """Closes before ``today``, oldest first. Raises ValueError on anything malformed."""
    out: list[tuple[date, Decimal]] = []
    for bar in bars:
        day, close = date.fromisoformat(str(bar.get("t"))[:10]), bar.get("c")
        if isinstance(close, int) and not isinstance(close, bool):
            close = Decimal(close)
        if not isinstance(close, Decimal) or not close.is_finite() or close <= 0:
            raise ValueError("bad close")
        if out and day <= out[-1][0]:
            raise ValueError("bars out of order")
        out.append((day, close))
    return [row for row in out if row[0] < today]  # today's bar is still moving


def decide(bars: Sequence[dict], held_qty: Decimal, today: date, *, fast_days: int,
           slow_days: int) -> Signal:
    try:
        closes = finished_closes(bars, today)
    except (ValueError, AttributeError):
        return Signal(NO_DATA, "BAD_PRICE_HISTORY")
    if len(closes) < slow_days:
        return Signal(NO_DATA, "NOT_ENOUGH_HISTORY")
    if today - closes[-1][0] > MAX_BAR_AGE:
        return Signal(NO_DATA, "PRICE_HISTORY_STALE")

    prices = [c for _, c in closes]
    close = prices[-1]
    fast = sum(prices[-fast_days:], Decimal("0")) / fast_days
    slow = sum(prices[-slow_days:], Decimal("0")) / slow_days
    if held_qty > 0:
        if close < fast:
            return Signal(SELL, "CLOSE_BELOW_FAST_AVERAGE", close, fast, slow)
        return Signal(HOLD, "HOLDING_TREND_INTACT", close, fast, slow)
    if close <= fast:
        return Signal(HOLD, "CLOSE_NOT_ABOVE_FAST_AVERAGE", close, fast, slow)
    if fast <= slow:
        return Signal(HOLD, "FAST_NOT_ABOVE_SLOW_AVERAGE", close, fast, slow)
    return Signal(BUY, "UPTREND", close, fast, slow)
