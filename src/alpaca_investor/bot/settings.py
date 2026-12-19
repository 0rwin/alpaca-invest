"""Human-approved bot settings (approved 2026-12-18). Changing them is a reviewed change."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import time, timedelta
from decimal import Decimal

from ..models import RiskLimits


@dataclass(frozen=True)
class BotSettings:
    # Master switch for sending paper orders. Turning it on needs the owner's approval.
    orders_enabled: bool = False
    symbols: tuple[str, ...] = ("SPY", "QQQ", "AAPL", "MSFT")
    fast_days: int = 50
    slow_days: int = 200
    history_days: int = 420  # calendar days of daily bars to request
    run_at: time = time(10, 0)  # New York time, taken from the broker's clock
    stop_before_close: timedelta = timedelta(minutes=30)
    proposal_life: timedelta = timedelta(minutes=2)
    limits: RiskLimits = RiskLimits(
        policy_version="paper-bot-v1",
        max_order_value=Decimal("1000"),
        max_position_value=Decimal("2000"),
        max_total_exposure=Decimal("10000"),
        max_orders_per_day=5,
        max_daily_realized_loss=Decimal("200"),
        max_quote_age=timedelta(seconds=30),
        max_limit_deviation=Decimal("0.005"),
        cost_buffer=Decimal("0.01"),
        min_order_value=Decimal("1"),
        allow_unleveraged_margin_account=True,  # paper only: live mode cannot start
    )


SETTINGS = BotSettings()
