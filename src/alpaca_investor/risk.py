"""Deterministic, deny-by-default pre-trade risk checks (CLAUDE.md §2.7, §3, §6, §7).

`evaluate_order` is a pure function: same inputs, same decision, no I/O, no
clock reads, no model calls. It reports every failed check, not just the first.
It never raises: unexpected input produces a denial.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from decimal import ROUND_UP, Decimal

from .models import (
    AccountSnapshot,
    AccountType,
    MarketSnapshot,
    OrderProposal,
    OrderType,
    PortfolioState,
    RiskDecision,
    RiskLimits,
    Side,
    SystemState,
    TimeInForce,
)

ALLOWED_ORDER_TYPES = frozenset({OrderType.LIMIT})
ALLOWED_TIME_IN_FORCE = frozenset({TimeInForce.DAY})
# VERIFY_WITH_ALPACA_CURRENT_DOCS: account status string meaning "can trade".
ACTIVE_ACCOUNT_STATUS = "ACTIVE"
MAX_CLOCK_SKEW = timedelta(seconds=2)
MONEY_QUANTUM = Decimal("0.0001")

_LIMIT_FIELDS = (
    "max_order_value",
    "max_position_value",
    "max_total_exposure",
    "max_orders_per_day",
    "max_daily_realized_loss",
    "max_quote_age",
    "max_limit_deviation",
    "cost_buffer",
    "min_order_value",
)


def evaluate_order(
    *,
    proposal: OrderProposal,
    client_order_id: str,
    account: AccountSnapshot,
    market: MarketSnapshot,
    portfolio: PortfolioState,
    limits: RiskLimits,
    system: SystemState,
    now: datetime,
) -> RiskDecision:
    try:
        reasons, max_cost = _evaluate(
            proposal, client_order_id, account, market, portfolio, limits, system, now
        )
    except Exception as exc:  # fail closed on anything unexpected
        reasons, max_cost = [f"EVALUATION_ERROR:{type(exc).__name__}"], None

    reasons = tuple(dict.fromkeys(reasons))  # dedupe, keep order
    return RiskDecision(
        approved=not reasons,
        reasons=reasons,
        policy_version=getattr(limits, "policy_version", "") or "",
        proposal_id=getattr(proposal, "proposal_id", None),
        client_order_id=client_order_id or None,
        max_cost=max_cost if not reasons else max_cost,
        evaluated_at=now,
        proposal=proposal,
    )


def _is_dec(*values) -> bool:
    return all(v is None or isinstance(v, Decimal) for v in values)


def _evaluate(proposal, cid, account, market, portfolio, limits, system, now):
    r: list[str] = []

    # --- system ---------------------------------------------------------
    if system.kill_switch_active:
        r.append("KILL_SWITCH_ACTIVE")
    if system.halted:
        r.append("TRADING_HALTED")

    # --- policy / limits are configured -------------------------------------
    if not limits.policy_version:
        r.append("RISK_POLICY_VERSION_MISSING")
    limits_ok = all(getattr(limits, f) is not None for f in _LIMIT_FIELDS)
    if not limits_ok:
        r.append("RISK_LIMIT_NOT_SET")

    # --- types: money must be Decimal ---------------------------------------
    quote = market.quote
    open_buys = portfolio.open_buy_reserved_by_symbol
    open_sells = portfolio.open_sell_qty_by_symbol
    open_orders_known = open_buys is not None and open_sells is not None
    if not open_orders_known:
        r.append("OPEN_ORDERS_UNKNOWN")
    money = [
        proposal.qty,
        proposal.limit_price,
        account.settled_cash,
        portfolio.open_buy_reserved,
        portfolio.daily_realized_loss,
        *(p.qty for p in portfolio.positions.values()),
        *(p.market_value for p in portfolio.positions.values()),
        *(open_buys or {}).values(),
        *(open_sells or {}).values(),
    ]
    if quote is not None:
        money += [quote.bid, quote.ask]
    if limits_ok:
        money += [
            limits.max_order_value,
            limits.max_position_value,
            limits.max_total_exposure,
            limits.max_daily_realized_loss,
            limits.max_limit_deviation,
            limits.cost_buffer,
            limits.min_order_value,
        ]
    types_ok = _is_dec(*money)
    if not types_ok:
        r.append("NON_DECIMAL_MONEY")

    # --- idempotency key ------------------------------------------------
    if not cid:
        r.append("MISSING_CLIENT_ORDER_ID")
    elif cid in portfolio.used_client_order_ids:
        r.append("DUPLICATE_CLIENT_ORDER_ID")

    # --- account: verified cash-only (CLAUDE.md §3) --------------------------
    unleveraged_margin_ok = (
        limits.allow_unleveraged_margin_account is True
        and account.account_type is AccountType.MARGIN
        and account.margin_enabled is False
        and account.shorting_enabled is False
    )
    if account.account_type is not AccountType.CASH and not unleveraged_margin_ok:
        r.append("ACCOUNT_NOT_VERIFIED_CASH")
    if account.margin_enabled is not False:
        r.append("MARGIN_NOT_CONFIRMED_DISABLED")
    if account.shorting_enabled is not False:
        r.append("SHORTING_NOT_CONFIRMED_DISABLED")
    if account.status != ACTIVE_ACCOUNT_STATUS:
        r.append("ACCOUNT_NOT_ACTIVE")
    if account.reconciled is not True:
        r.append("ACCOUNT_NOT_RECONCILED")
    if now - account.as_of > limits.max_account_snapshot_age or account.as_of > now + MAX_CLOCK_SKEW:
        r.append("ACCOUNT_SNAPSHOT_STALE")
    if account.settled_cash is None:
        r.append("SETTLED_CASH_UNKNOWN")

    # --- proposal shape ----------------------------------------------------
    if now >= proposal.expires_at:
        r.append("PROPOSAL_EXPIRED")
    if proposal.order_type not in ALLOWED_ORDER_TYPES:
        r.append("ORDER_TYPE_NOT_ALLOWED")
    if proposal.time_in_force not in ALLOWED_TIME_IN_FORCE:
        r.append("TIME_IN_FORCE_NOT_ALLOWED")
    if proposal.extended_hours is not False:
        r.append("EXTENDED_HOURS_DISABLED")
    qty_ok = types_ok and proposal.qty is not None and proposal.qty > 0
    if not qty_ok:
        r.append("INVALID_QUANTITY")
    limit_ok = types_ok and proposal.limit_price is not None and proposal.limit_price > 0
    if not limit_ok and proposal.order_type in ALLOWED_ORDER_TYPES:
        r.append("INVALID_LIMIT_PRICE")

    # --- market / instrument ------------------------------------------------
    if market.is_open is not True:
        r.append("MARKET_NOT_OPEN")
    if market.symbol_tradable is not True:
        r.append("SYMBOL_NOT_TRADABLE")
    if market.symbol_halted is not False:
        r.append("SYMBOL_HALTED_OR_UNKNOWN")
    if qty_ok and proposal.qty != proposal.qty.to_integral_value() and market.fractionable is not True:
        r.append("FRACTIONAL_NOT_SUPPORTED")

    # --- quote quality ----------------------------------------------------
    quote_ok = False
    if quote is None:
        r.append("QUOTE_MISSING")
    elif quote.symbol != proposal.symbol:
        r.append("QUOTE_SYMBOL_MISMATCH")
    elif (
        not types_ok
        or quote.bid is None
        or quote.ask is None
        or quote.timestamp is None
        or quote.bid <= 0
        or quote.ask <= 0
        or quote.bid > quote.ask
        or quote.timestamp > now + MAX_CLOCK_SKEW
    ):
        r.append("QUOTE_MALFORMED")
    elif limits_ok and now - quote.timestamp > limits.max_quote_age:
        r.append("QUOTE_STALE")
    else:
        quote_ok = True

    # --- numeric checks need clean inputs --------------------------------------
    max_cost = None
    if not (types_ok and limits_ok and qty_ok and limit_ok and open_orders_known):
        return r, max_cost

    if (
        any(v < 0 for v in (*open_buys.values(), *open_sells.values()))
        or sum(open_buys.values(), Decimal("0")) != portfolio.open_buy_reserved
    ):
        r.append("OPEN_ORDERS_INCONSISTENT")

    notional = proposal.qty * proposal.limit_price
    if notional < limits.min_order_value:
        r.append("ORDER_BELOW_MINIMUM")

    if quote_ok:
        dev = limits.max_limit_deviation
        if proposal.side is Side.BUY and proposal.limit_price > quote.ask * (1 + dev):
            r.append("LIMIT_PRICE_OUT_OF_BOUNDS")
        if proposal.side is Side.SELL and proposal.limit_price < quote.bid * (1 - dev):
            r.append("LIMIT_PRICE_OUT_OF_BOUNDS")

    if portfolio.orders_submitted_today >= limits.max_orders_per_day:
        r.append("ORDER_COUNT_LIMIT_REACHED")
    if portfolio.daily_realized_loss >= limits.max_daily_realized_loss:
        r.append("DAILY_LOSS_LIMIT_REACHED")

    held = portfolio.positions.get(proposal.symbol)
    if proposal.side is Side.BUY:
        max_cost = (notional * (1 + limits.cost_buffer)).quantize(MONEY_QUANTUM, rounding=ROUND_UP)
        if max_cost > limits.max_order_value:
            r.append("ORDER_VALUE_CAP_EXCEEDED")
        if account.settled_cash is not None:
            if max_cost > account.settled_cash - portfolio.open_buy_reserved:
                r.append("INSUFFICIENT_SETTLED_CASH")
        held_value = held.market_value if held else Decimal("0")
        open_buy_value = open_buys.get(proposal.symbol, Decimal("0"))
        if held_value + open_buy_value + max_cost > limits.max_position_value:
            r.append("POSITION_CAP_EXCEEDED")
        exposure = sum((p.market_value for p in portfolio.positions.values()), Decimal("0"))
        if exposure + portfolio.open_buy_reserved + max_cost > limits.max_total_exposure:
            r.append("TOTAL_EXPOSURE_CAP_EXCEEDED")
    elif proposal.side is Side.SELL:
        max_cost = Decimal("0")
        if notional > limits.max_order_value:
            r.append("ORDER_VALUE_CAP_EXCEEDED")
        already_selling = open_sells.get(proposal.symbol, Decimal("0"))
        if held is None or proposal.qty > held.qty - already_selling:
            r.append("SELL_EXCEEDS_POSITION")  # no shorting, ever
    else:
        r.append("INVALID_SIDE")

    return r, max_cost
