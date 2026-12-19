from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from alpaca_investor.models import (
    AccountSnapshot,
    AccountType,
    MarketSnapshot,
    OrderProposal,
    OrderType,
    PortfolioState,
    Position,
    Quote,
    RiskLimits,
    Side,
    SystemState,
    TimeInForce,
)

NOW = datetime(2026, 12, 18, 15, 0, tzinfo=timezone.utc)


@pytest.fixture
def now():
    return NOW


@pytest.fixture
def limits():
    return RiskLimits(
        policy_version="risk-v0.1.0",
        max_order_value=Decimal("100"),
        max_position_value=Decimal("250"),
        max_total_exposure=Decimal("500"),
        max_orders_per_day=3,
        max_daily_realized_loss=Decimal("25"),
        max_quote_age=timedelta(seconds=15),
        max_limit_deviation=Decimal("0.01"),
        cost_buffer=Decimal("0.02"),
        min_order_value=Decimal("1"),
    )


@pytest.fixture
def proposal():
    return OrderProposal(
        proposal_id="prop-0001",
        symbol="AAPL",
        side=Side.BUY,
        qty=Decimal("0.5"),
        order_type=OrderType.LIMIT,
        limit_price=Decimal("100.00"),
        time_in_force=TimeInForce.DAY,
        expires_at=NOW + timedelta(minutes=5),
        extended_hours=False,
    )


@pytest.fixture
def account():
    return AccountSnapshot(
        account_type=AccountType.CASH,
        status="ACTIVE",
        settled_cash=Decimal("1000"),
        margin_enabled=False,
        shorting_enabled=False,
        reconciled=True,
        as_of=NOW - timedelta(seconds=5),
    )


@pytest.fixture
def market():
    return MarketSnapshot(
        is_open=True,
        symbol_tradable=True,
        symbol_halted=False,
        fractionable=True,
        quote=Quote(
            symbol="AAPL",
            bid=Decimal("99.90"),
            ask=Decimal("100.00"),
            timestamp=NOW - timedelta(seconds=2),
        ),
    )


@pytest.fixture
def portfolio():
    return PortfolioState(
        positions={"MSFT": Position(qty=Decimal("1"), market_value=Decimal("150"))},
        open_buy_reserved=Decimal("0"),
        orders_submitted_today=0,
        daily_realized_loss=Decimal("0"),
        used_client_order_ids=frozenset(),
        open_buy_reserved_by_symbol={},
        open_sell_qty_by_symbol={},
    )


@pytest.fixture
def system():
    return SystemState(kill_switch_active=False, halted=False)
