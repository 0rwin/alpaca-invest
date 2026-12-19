"""CLAUDE.md §2.7, §3, §6, §7, §13: deterministic, deny-by-default risk checks."""
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import pytest

from alpaca_investor.models import AccountType, OrderType, Position, Quote, Side, TimeInForce
from alpaca_investor.risk import evaluate_order

CID = "aiv1-test"


def run(proposal, account, market, portfolio, limits, system, now, cid=CID):
    return evaluate_order(
        proposal=proposal,
        client_order_id=cid,
        account=account,
        market=market,
        portfolio=portfolio,
        limits=limits,
        system=system,
        now=now,
    )


def assert_denied(decision, code):
    assert decision.approved is False
    assert code in decision.reasons, decision.reasons


@pytest.fixture
def ctx(proposal, account, market, portfolio, limits, system, now):
    return dict(
        proposal=proposal,
        account=account,
        market=market,
        portfolio=portfolio,
        limits=limits,
        system=system,
        now=now,
    )


def evaluate(ctx, **overrides):
    args = {**ctx, **overrides}
    return run(**args)


# --- happy path -----------------------------------------------------------


def test_clean_proposal_is_approved(ctx):
    d = evaluate(ctx)
    assert d.approved is True, d.reasons
    assert d.reasons == ()
    assert d.policy_version == "risk-v0.1.0"
    assert d.proposal_id == "prop-0001"
    assert d.client_order_id == CID
    # 0.5 * 100.00 * 1.02 buffer
    assert d.max_cost == Decimal("51.0000")


def test_money_is_decimal_not_float(ctx):
    d = evaluate(ctx)
    assert isinstance(d.max_cost, Decimal)


def test_float_inputs_are_rejected(ctx):
    bad = replace(ctx["proposal"], qty=0.5)  # type: ignore[arg-type]
    assert_denied(evaluate(ctx, proposal=bad), "NON_DECIMAL_MONEY")


def test_evaluation_is_pure(ctx):
    assert evaluate(ctx) == evaluate(ctx)


# --- system state -----------------------------------------------------------


def test_kill_switch_denies(ctx):
    s = replace(ctx["system"], kill_switch_active=True)
    assert_denied(evaluate(ctx, system=s), "KILL_SWITCH_ACTIVE")


def test_halt_denies(ctx):
    s = replace(ctx["system"], halted=True, halt_reason="UNKNOWN_SUBMISSION_STATE")
    assert_denied(evaluate(ctx, system=s), "TRADING_HALTED")


def test_daily_loss_limit_denies(ctx):
    p = replace(ctx["portfolio"], daily_realized_loss=Decimal("25"))
    assert_denied(evaluate(ctx, portfolio=p), "DAILY_LOSS_LIMIT_REACHED")


def test_order_count_limit_denies(ctx):
    p = replace(ctx["portfolio"], orders_submitted_today=3)
    assert_denied(evaluate(ctx, portfolio=p), "ORDER_COUNT_LIMIT_REACHED")


def test_duplicate_client_order_id_denies(ctx):
    p = replace(ctx["portfolio"], used_client_order_ids=frozenset({CID}))
    assert_denied(evaluate(ctx, portfolio=p), "DUPLICATE_CLIENT_ORDER_ID")


def test_missing_client_order_id_denies(ctx):
    d = run(**ctx, cid="")
    assert_denied(d, "MISSING_CLIENT_ORDER_ID")


# --- limits must be configured ---------------------------------------------


@pytest.mark.parametrize(
    "field",
    ["max_order_value", "max_position_value", "max_total_exposure", "max_daily_realized_loss",
     "max_orders_per_day", "max_quote_age", "max_limit_deviation", "cost_buffer", "min_order_value"],
)
def test_unset_limit_denies(ctx, field):
    lim = replace(ctx["limits"], **{field: None})
    assert_denied(evaluate(ctx, limits=lim), "RISK_LIMIT_NOT_SET")


def test_missing_policy_version_denies(ctx):
    lim = replace(ctx["limits"], policy_version="")
    assert_denied(evaluate(ctx, limits=lim), "RISK_POLICY_VERSION_MISSING")


# --- account / margin -------------------------------------------------------


@pytest.mark.parametrize("acct_type", [AccountType.UNKNOWN, AccountType.MARGIN])
def test_non_cash_account_denies(ctx, acct_type):
    a = replace(ctx["account"], account_type=acct_type)
    assert_denied(evaluate(ctx, account=a), "ACCOUNT_NOT_VERIFIED_CASH")


@pytest.mark.parametrize("value", [True, None])
def test_margin_enabled_or_unknown_denies(ctx, value):
    a = replace(ctx["account"], margin_enabled=value)
    assert_denied(evaluate(ctx, account=a), "MARGIN_NOT_CONFIRMED_DISABLED")


@pytest.mark.parametrize("value", [True, None])
def test_shorting_enabled_or_unknown_denies(ctx, value):
    a = replace(ctx["account"], shorting_enabled=value)
    assert_denied(evaluate(ctx, account=a), "SHORTING_NOT_CONFIRMED_DISABLED")


def test_inactive_account_denies(ctx):
    a = replace(ctx["account"], status="ACCOUNT_UPDATED")
    assert_denied(evaluate(ctx, account=a), "ACCOUNT_NOT_ACTIVE")


def test_unreconciled_account_denies(ctx):
    a = replace(ctx["account"], reconciled=False)
    assert_denied(evaluate(ctx, account=a), "ACCOUNT_NOT_RECONCILED")


def test_stale_account_snapshot_denies(ctx, now):
    a = replace(ctx["account"], as_of=now - timedelta(minutes=10))
    assert_denied(evaluate(ctx, account=a), "ACCOUNT_SNAPSHOT_STALE")


def test_missing_settled_cash_denies(ctx):
    a = replace(ctx["account"], settled_cash=None)
    assert_denied(evaluate(ctx, account=a), "SETTLED_CASH_UNKNOWN")


def test_insufficient_settled_cash_denies(ctx):
    a = replace(ctx["account"], settled_cash=Decimal("50"))  # need 51.00
    assert_denied(evaluate(ctx, account=a), "INSUFFICIENT_SETTLED_CASH")


def test_open_buy_orders_reserve_cash(ctx):
    p = replace(ctx["portfolio"], open_buy_reserved=Decimal("960"))
    assert_denied(evaluate(ctx, portfolio=p), "INSUFFICIENT_SETTLED_CASH")


# --- proposal shape ---------------------------------------------------------


def test_expired_proposal_denies(ctx, now):
    p = replace(ctx["proposal"], expires_at=now)
    assert_denied(evaluate(ctx, proposal=p), "PROPOSAL_EXPIRED")


def test_market_order_denies(ctx):
    p = replace(ctx["proposal"], order_type=OrderType.MARKET, limit_price=None)
    assert_denied(evaluate(ctx, proposal=p), "ORDER_TYPE_NOT_ALLOWED")


def test_non_day_tif_denies(ctx):
    p = replace(ctx["proposal"], time_in_force=TimeInForce.GTC)
    assert_denied(evaluate(ctx, proposal=p), "TIME_IN_FORCE_NOT_ALLOWED")


@pytest.mark.parametrize("qty", [Decimal("0"), Decimal("-1")])
def test_non_positive_qty_denies(ctx, qty):
    p = replace(ctx["proposal"], qty=qty)
    assert_denied(evaluate(ctx, proposal=p), "INVALID_QUANTITY")


def test_non_positive_limit_denies(ctx):
    p = replace(ctx["proposal"], limit_price=Decimal("0"))
    assert_denied(evaluate(ctx, proposal=p), "INVALID_LIMIT_PRICE")


def test_extended_hours_denies(ctx):
    p = replace(ctx["proposal"], extended_hours=True)
    assert_denied(evaluate(ctx, proposal=p), "EXTENDED_HOURS_DISABLED")


def test_tiny_order_denies(ctx):
    p = replace(ctx["proposal"], qty=Decimal("0.005"))  # $0.50
    assert_denied(evaluate(ctx, proposal=p), "ORDER_BELOW_MINIMUM")


def test_symbol_mismatch_between_proposal_and_quote_denies(ctx):
    q = replace(ctx["market"].quote, symbol="MSFT")
    m = replace(ctx["market"], quote=q)
    assert_denied(evaluate(ctx, market=m), "QUOTE_SYMBOL_MISMATCH")


# --- market / data ----------------------------------------------------------


@pytest.mark.parametrize("value", [False, None])
def test_market_closed_or_unknown_denies(ctx, value):
    m = replace(ctx["market"], is_open=value)
    assert_denied(evaluate(ctx, market=m), "MARKET_NOT_OPEN")


@pytest.mark.parametrize("value", [False, None])
def test_untradable_symbol_denies(ctx, value):
    m = replace(ctx["market"], symbol_tradable=value)
    assert_denied(evaluate(ctx, market=m), "SYMBOL_NOT_TRADABLE")


@pytest.mark.parametrize("value", [True, None])
def test_halted_symbol_denies(ctx, value):
    m = replace(ctx["market"], symbol_halted=value)
    assert_denied(evaluate(ctx, market=m), "SYMBOL_HALTED_OR_UNKNOWN")


@pytest.mark.parametrize("value", [False, None])
def test_fractional_qty_on_non_fractionable_symbol_denies(ctx, value):
    m = replace(ctx["market"], fractionable=value)
    assert_denied(evaluate(ctx, market=m), "FRACTIONAL_NOT_SUPPORTED")


def test_whole_share_on_non_fractionable_symbol_is_fine(ctx):
    m = replace(ctx["market"], fractionable=False)
    p = replace(ctx["proposal"], qty=Decimal("1")) # 1 * 100 * 1.02 = 102 > 100 cap
    lim = replace(ctx["limits"], max_order_value=Decimal("200"))
    d = evaluate(ctx, market=m, proposal=p, limits=lim)
    assert d.approved, d.reasons


def test_missing_quote_denies(ctx):
    m = replace(ctx["market"], quote=None)
    assert_denied(evaluate(ctx, market=m), "QUOTE_MISSING")


def test_stale_quote_denies(ctx, now):
    q = replace(ctx["market"].quote, timestamp=now - timedelta(seconds=16))
    m = replace(ctx["market"], quote=q)
    assert_denied(evaluate(ctx, market=m), "QUOTE_STALE")


def test_future_dated_quote_denies(ctx, now):
    q = replace(ctx["market"].quote, timestamp=now + timedelta(seconds=30))
    m = replace(ctx["market"], quote=q)
    assert_denied(evaluate(ctx, market=m), "QUOTE_MALFORMED")


@pytest.mark.parametrize(
    "bid,ask",
    [(Decimal("101"), Decimal("100")), (Decimal("0"), Decimal("100")), (Decimal("99"), Decimal("-1"))],
)
def test_crossed_or_non_positive_quote_denies(ctx, bid, ask):
    q = replace(ctx["market"].quote, bid=bid, ask=ask)
    m = replace(ctx["market"], quote=q)
    assert_denied(evaluate(ctx, market=m), "QUOTE_MALFORMED")


def test_buy_limit_too_far_above_ask_denies(ctx):
    p = replace(ctx["proposal"], limit_price=Decimal("101.01"))  # > 1% over ask 100
    assert_denied(evaluate(ctx, proposal=p), "LIMIT_PRICE_OUT_OF_BOUNDS")


def test_sell_limit_too_far_below_bid_denies(ctx):
    pf = replace(ctx["portfolio"], positions={"AAPL": Position(Decimal("1"), Decimal("100"))})
    p = replace(ctx["proposal"], side=Side.SELL, limit_price=Decimal("98.80"))  # < bid 99.90 * 0.99
    assert_denied(evaluate(ctx, proposal=p, portfolio=pf), "LIMIT_PRICE_OUT_OF_BOUNDS")


# --- caps -------------------------------------------------------------------


def test_order_value_cap_denies(ctx):
    p = replace(ctx["proposal"], qty=Decimal("1"))  # 102 > 100
    assert_denied(evaluate(ctx, proposal=p), "ORDER_VALUE_CAP_EXCEEDED")


def test_position_cap_denies(ctx):
    pf = replace(ctx["portfolio"], positions={"AAPL": Position(Decimal("2"), Decimal("200"))})
    assert_denied(evaluate(ctx, portfolio=pf), "POSITION_CAP_EXCEEDED")


def test_total_exposure_cap_denies(ctx):
    pf = replace(
        ctx["portfolio"],
        positions={
            "MSFT": Position(Decimal("1"), Decimal("240")),
            "GOOG": Position(Decimal("1"), Decimal("240")),
        },
    )
    assert_denied(evaluate(ctx, portfolio=pf), "TOTAL_EXPOSURE_CAP_EXCEEDED")


# --- sells / no shorting ----------------------------------------------------


def test_sell_without_position_denies(ctx):
    p = replace(ctx["proposal"], side=Side.SELL, limit_price=Decimal("99.90"))
    assert_denied(evaluate(ctx, proposal=p), "SELL_EXCEEDS_POSITION")


def test_sell_more_than_held_denies(ctx):
    pf = replace(ctx["portfolio"], positions={"AAPL": Position(Decimal("0.25"), Decimal("25"))})
    p = replace(ctx["proposal"], side=Side.SELL, limit_price=Decimal("99.90"))
    assert_denied(evaluate(ctx, proposal=p, portfolio=pf), "SELL_EXCEEDS_POSITION")


def test_sell_of_held_shares_is_approved(ctx):
    pf = replace(ctx["portfolio"], positions={"AAPL": Position(Decimal("1"), Decimal("100"))})
    p = replace(ctx["proposal"], side=Side.SELL, limit_price=Decimal("99.90"))
    d = evaluate(ctx, proposal=p, portfolio=pf)
    assert d.approved, d.reasons


# --- deny-by-default aggregation -------------------------------------------


def test_every_failure_is_reported(ctx):
    s = replace(ctx["system"], kill_switch_active=True)
    a = replace(ctx["account"], account_type=AccountType.UNKNOWN)
    m = replace(ctx["market"], is_open=False)
    d = evaluate(ctx, system=s, account=a, market=m)
    assert {"KILL_SWITCH_ACTIVE", "ACCOUNT_NOT_VERIFIED_CASH", "MARKET_NOT_OPEN"} <= set(d.reasons)


def test_unexpected_input_type_denies_instead_of_raising(ctx):
    d = evaluate(ctx, market=None)
    assert d.approved is False
    assert d.reasons  # some reason, never an exception


# --- open orders count towards limits ---------------------------------------


def test_second_sell_of_the_same_shares_denies(ctx):
    pf = replace(ctx["portfolio"], positions={"AAPL": Position(Decimal("0.5"), Decimal("50"))},
                 open_sell_qty_by_symbol={"AAPL": Decimal("0.5")})
    p = replace(ctx["proposal"], side=Side.SELL, limit_price=Decimal("99.90"))
    assert_denied(evaluate(ctx, proposal=p, portfolio=pf), "SELL_EXCEEDS_POSITION")


def test_sell_of_shares_not_already_being_sold_is_approved(ctx):
    pf = replace(ctx["portfolio"], positions={"AAPL": Position(Decimal("1"), Decimal("100"))},
                 open_sell_qty_by_symbol={"AAPL": Decimal("0.5")})
    p = replace(ctx["proposal"], side=Side.SELL, limit_price=Decimal("99.90"))
    d = evaluate(ctx, proposal=p, portfolio=pf)
    assert d.approved, d.reasons


def test_open_buys_count_towards_position_cap(ctx):
    pf = replace(ctx["portfolio"], positions={"AAPL": Position(Decimal("1.5"), Decimal("150"))},
                 open_buy_reserved=Decimal("99"),
                 open_buy_reserved_by_symbol={"AAPL": Decimal("99")})
    assert evaluate(ctx, portfolio=pf).reasons == ("POSITION_CAP_EXCEEDED",)


@pytest.mark.parametrize("field", ["open_buy_reserved_by_symbol", "open_sell_qty_by_symbol"])
def test_unknown_open_orders_deny(ctx, field):
    pf = replace(ctx["portfolio"], **{field: None})
    assert_denied(evaluate(ctx, portfolio=pf), "OPEN_ORDERS_UNKNOWN")


@pytest.mark.parametrize("changes", [
    {"open_buy_reserved": Decimal("10")},  # total says open buys, breakdown says none
    {"open_sell_qty_by_symbol": {"AAPL": Decimal("-1")}},
])
def test_inconsistent_open_orders_deny(ctx, changes):
    pf = replace(ctx["portfolio"], **changes)
    assert_denied(evaluate(ctx, portfolio=pf), "OPEN_ORDERS_INCONSISTENT")


# --- paper exception: margin-type account without leverage ---------------------


@pytest.mark.parametrize("allowed,changes,ok", [
    (True, {}, True),
    (False, {}, False),
    (True, {"margin_enabled": True}, False),
    (True, {"margin_enabled": None}, False),
    (True, {"shorting_enabled": True}, False),
    (True, {"shorting_enabled": None}, False),
    (True, {"account_type": AccountType.UNKNOWN}, False),
])
def test_unleveraged_margin_account(ctx, allowed, changes, ok):
    account = replace(ctx["account"], **{"account_type": AccountType.MARGIN, **changes})
    limits = replace(ctx["limits"], allow_unleveraged_margin_account=allowed)
    d = evaluate(ctx, account=account, limits=limits)
    assert d.approved is ok
    assert ("ACCOUNT_NOT_VERIFIED_CASH" in d.reasons) is not ok


def test_margin_account_is_denied_unless_the_exception_is_set(ctx):
    assert ctx["limits"].allow_unleveraged_margin_account is False
