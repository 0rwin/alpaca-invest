"""Turn broker replies into the risk engine's inputs. Pure functions; unknown stays unknown.

VERIFY_WITH_ALPACA_CURRENT_DOCS: every broker field name used here.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, tzinfo
from decimal import Decimal, InvalidOperation
from typing import Mapping, Optional, Sequence

from ..broker import CLIENT_ORDER_ID_PREFIX
from ..models import (
    AccountSnapshot, AccountType, MarketSnapshot, PortfolioState, Position, Quote)

_FRACTION = re.compile(r"\.(\d{1,6})\d*")


class BadReply(ValueError):
    """A broker reply was missing something needed. The short code says what."""


def dec(value) -> Optional[Decimal]:
    if value is None or isinstance(value, (bool, float)):
        return None
    try:
        d = Decimal(str(value))
    except InvalidOperation:
        return None
    return d if d.is_finite() else None


def need(value, code: str) -> Decimal:
    d = dec(value)
    if d is None:
        raise BadReply(code)
    return d


def parse_time(value) -> datetime:
    """Broker timestamps can carry nanoseconds; Python keeps microseconds."""
    if not isinstance(value, str):
        raise BadReply("BAD_TIMESTAMP")
    try:
        t = datetime.fromisoformat(_FRACTION.sub(r".\1", value.replace("Z", "+00:00")))
    except ValueError:
        raise BadReply("BAD_TIMESTAMP") from None
    if t.tzinfo is None:
        raise BadReply("BAD_TIMESTAMP")
    return t


@dataclass(frozen=True)
class Book:
    """What this bot's own fills add up to, using average cost."""

    qty: Mapping[str, Decimal] = field(default_factory=dict)
    realized_today: Decimal = Decimal("0")
    sale_proceeds_today: Decimal = Decimal("0")
    orders_today: int = 0


def is_ours(order: Mapping) -> bool:
    return str(order.get("client_order_id") or "").startswith(CLIENT_ORDER_ID_PREFIX)


def build_book(orders: Sequence[Mapping], today: date, market_tz: tzinfo) -> Book:
    """``orders`` must be the complete order history, or the result is wrong."""
    fills, count = [], 0
    for o in orders:
        submitted = parse_time(o.get("submitted_at"))
        if submitted.astimezone(market_tz).date() == today:
            count += 1  # orders placed elsewhere use up the daily limit too
        if not is_ours(o):
            continue
        filled = need(o.get("filled_qty"), "FILL_QUANTITY_UNKNOWN")
        if filled == 0:
            continue
        price = need(o.get("filled_avg_price"), "FILL_PRICE_UNKNOWN")
        at = parse_time(o["filled_at"]) if o.get("filled_at") else submitted
        fills.append((at, o.get("symbol"), o.get("side"), filled, price))

    qty: dict[str, Decimal] = {}
    cost: dict[str, Decimal] = {}
    realized = proceeds = Decimal("0")
    for at, symbol, side, filled, price in sorted(fills, key=lambda f: f[0]):
        held = qty.get(symbol, Decimal("0"))
        if side == "buy":
            qty[symbol] = held + filled
            cost[symbol] = cost.get(symbol, Decimal("0")) + filled * price
        elif side == "sell" and filled <= held:
            average = cost[symbol] / held
            qty[symbol], cost[symbol] = held - filled, cost[symbol] - average * filled
            if at.astimezone(market_tz).date() == today:
                realized += (price - average) * filled
                proceeds += price * filled
        else:
            raise BadReply("FILLS_DO_NOT_ADD_UP")
    return Book({s: q for s, q in qty.items() if q}, realized, proceeds, count)


def open_order_totals(
    orders: Sequence[Mapping],
) -> tuple[Optional[dict[str, Decimal]], Optional[dict[str, Decimal]]]:
    """Cash reserved by open buys and shares in open sells. None when any is unknown."""
    buys: dict[str, Decimal] = {}
    sells: dict[str, Decimal] = {}
    for o in orders:
        symbol, side = o.get("symbol"), o.get("side")
        qty, filled, limit = dec(o.get("qty")), dec(o.get("filled_qty")), dec(o.get("limit_price"))
        if not symbol or qty is None or filled is None or filled > qty:
            return None, None
        if side == "sell":
            sells[symbol] = sells.get(symbol, Decimal("0")) + qty - filled
        elif side == "buy" and limit is not None:
            buys[symbol] = buys.get(symbol, Decimal("0")) + (qty - filled) * limit
        else:
            return None, None
    return buys, sells


def positions(raw: Sequence[Mapping]) -> dict[str, Position]:
    out = {}
    for p in raw:
        symbol = p.get("symbol")
        qty, value = need(p.get("qty"), "POSITION_UNKNOWN"), need(p.get("market_value"), "POSITION_UNKNOWN")
        if not symbol or symbol in out or qty <= 0:
            raise BadReply("POSITION_UNKNOWN")  # includes any short position
        out[symbol] = Position(qty=qty, market_value=value)
    return out


def reconciliation_problems(held: Mapping[str, Position], book: Book, open_orders: Sequence[Mapping],
                            all_orders: Sequence[Mapping], ledger_ids: frozenset[str]) -> list[str]:
    """Everything in the account must be explained by this bot's own recorded orders."""
    out = []
    if {s: p.qty for s, p in held.items()} != dict(book.qty):
        out.append("POSITIONS_DO_NOT_MATCH_BOT_ORDERS")
    if any(not is_ours(o) for o in open_orders):
        out.append("OPEN_ORDER_FROM_ELSEWHERE")
    if any(is_ours(o) and o.get("client_order_id") not in ledger_ids
           for o in (*open_orders, *all_orders)):
        out.append("ORDER_MISSING_FROM_LEDGER")
    return out


def account_snapshot(raw: Mapping, book: Book, reconciled: bool, as_of: datetime) -> AccountSnapshot:
    multiplier, cash = dec(raw.get("multiplier")), dec(raw.get("cash"))
    shorting = raw.get("shorting_enabled")
    return AccountSnapshot(
        # Alpaca opens every account as a margin account, so this is never reported as CASH.
        account_type=AccountType.UNKNOWN if multiplier is None else AccountType.MARGIN,
        status=raw.get("status"),
        # Today's sale proceeds have not settled, so they are not spendable yet.
        settled_cash=None if cash is None else max(Decimal("0"), cash - book.sale_proceeds_today),
        margin_enabled=None if multiplier is None else multiplier != 1,
        shorting_enabled=shorting if isinstance(shorting, bool) else None,
        reconciled=reconciled,
        as_of=as_of,
    )


def portfolio_state(held: Mapping[str, Position], book: Book, open_orders: Sequence[Mapping],
                    ledger_ids: frozenset[str]) -> PortfolioState:
    buys, sells = open_order_totals(open_orders)
    return PortfolioState(
        positions=held,
        open_buy_reserved=sum((buys or {}).values(), Decimal("0")),
        orders_submitted_today=book.orders_today,
        daily_realized_loss=max(Decimal("0"), -book.realized_today),
        used_client_order_ids=ledger_ids,
        open_buy_reserved_by_symbol=buys,
        open_sell_qty_by_symbol=sells,
    )


def market_snapshot(symbol: str, is_open, asset: Mapping, quote: Mapping, now: datetime,
                    max_quote_age: timedelta) -> MarketSnapshot:
    q = Quote(symbol=symbol, bid=dec(quote.get("bp")), ask=dec(quote.get("ap")),
              timestamp=parse_time(quote.get("t")))
    tradable = asset.get("symbol") == symbol and asset.get("tradable") is True \
        and asset.get("status") == "active"
    fresh = now - q.timestamp <= max_quote_age
    return MarketSnapshot(
        is_open=is_open if isinstance(is_open, bool) else None,
        symbol_tradable=tradable,
        # No halt feed exists, so "not halted" needs a tradable symbol and a fresh quote.
        symbol_halted=False if tradable and fresh else None,
        fractionable=asset.get("fractionable") is True,
        quote=q,
    )
