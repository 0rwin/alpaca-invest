"""Immutable value types shared by the risk engine and broker adapter.

All money and quantities are Decimal (CLAUDE.md §7). `None` means "unknown",
and every check treats unknown as a failure.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from enum import Enum
from typing import Mapping, Optional


class Side(Enum):
    BUY = "buy"
    SELL = "sell"


class OrderType(Enum):
    LIMIT = "limit"
    MARKET = "market"
    STOP = "stop"
    STOP_LIMIT = "stop_limit"


class TimeInForce(Enum):
    DAY = "day"
    GTC = "gtc"
    IOC = "ioc"
    FOK = "fok"
    OPG = "opg"
    CLS = "cls"


class AccountType(Enum):
    UNKNOWN = "unknown"
    CASH = "cash"
    MARGIN = "margin"


@dataclass(frozen=True)
class OrderProposal:
    proposal_id: str
    symbol: str
    side: Side
    qty: Decimal
    order_type: OrderType
    limit_price: Optional[Decimal]
    time_in_force: TimeInForce
    expires_at: datetime
    extended_hours: bool = False


@dataclass(frozen=True)
class AccountSnapshot:
    """Account type must be human-confirmed and broker-reported (CLAUDE.md §3)."""

    account_type: AccountType
    status: Optional[str]
    settled_cash: Optional[Decimal]
    margin_enabled: Optional[bool]
    shorting_enabled: Optional[bool]
    reconciled: bool
    as_of: datetime


@dataclass(frozen=True)
class Quote:
    symbol: str
    bid: Optional[Decimal]
    ask: Optional[Decimal]
    timestamp: Optional[datetime]


@dataclass(frozen=True)
class MarketSnapshot:
    is_open: Optional[bool]  # regular session only, from the broker calendar/clock
    symbol_tradable: Optional[bool]
    symbol_halted: Optional[bool]
    fractionable: Optional[bool]
    quote: Optional[Quote]


@dataclass(frozen=True)
class Position:
    qty: Decimal
    market_value: Decimal


@dataclass(frozen=True)
class PortfolioState:
    positions: Mapping[str, Position]
    open_buy_reserved: Decimal
    orders_submitted_today: int
    daily_realized_loss: Decimal  # positive number = loss
    used_client_order_ids: frozenset[str] = field(default_factory=frozenset)
    # Per-symbol open orders. None means unknown and denies every order; {} means none open.
    # The buy amounts must add up to open_buy_reserved.
    open_buy_reserved_by_symbol: Optional[Mapping[str, Decimal]] = None
    open_sell_qty_by_symbol: Optional[Mapping[str, Decimal]] = None


@dataclass(frozen=True)
class RiskLimits:
    """Human-set absolute limits (CLAUDE.md §5). Any None denies every order."""

    policy_version: str
    max_order_value: Optional[Decimal]
    max_position_value: Optional[Decimal]
    max_total_exposure: Optional[Decimal]
    max_orders_per_day: Optional[int]
    max_daily_realized_loss: Optional[Decimal]
    max_quote_age: Optional[timedelta]
    max_limit_deviation: Optional[Decimal]  # fraction of reference price, e.g. 0.01
    cost_buffer: Optional[Decimal]  # fraction reserved for movement/fees/rounding
    min_order_value: Optional[Decimal]
    max_account_snapshot_age: timedelta = timedelta(seconds=60)
    # CLAUDE.md §11 paper exception: accept a margin-type account that has no leverage.
    # The separate margin and shorting checks still apply to it.
    allow_unleveraged_margin_account: bool = False


@dataclass(frozen=True)
class SystemState:
    kill_switch_active: bool
    halted: bool
    halt_reason: Optional[str] = None


@dataclass(frozen=True)
class RiskDecision:
    approved: bool
    reasons: tuple[str, ...]
    policy_version: str
    proposal_id: Optional[str]
    client_order_id: Optional[str]
    max_cost: Optional[Decimal]
    evaluated_at: datetime
    # The exact proposal that was checked. The broker adapter refuses any other.
    proposal: Optional[OrderProposal] = None

    def to_record(self) -> dict:
        return {
            "approved": self.approved,
            "reasons": list(self.reasons),
            "policy_version": self.policy_version,
            "proposal_id": self.proposal_id,
            "client_order_id": self.client_order_id,
            "max_cost": None if self.max_cost is None else str(self.max_cost),
            "evaluated_at": self.evaluated_at.isoformat(),
        }
