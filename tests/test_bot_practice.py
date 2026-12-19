"""Paper bot, practice mode: strategy, broker snapshots, full runs and scheduling."""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal as D
from pathlib import Path

import pytest

from alpaca_investor.bot import snapshots as snap
from alpaca_investor.bot.practice import Bot, Paths, ReadOnlyBroker, is_due, run_cycle
from alpaca_investor.bot.settings import SETTINGS
from alpaca_investor.bot.strategy import decide
from alpaca_investor.broker import client_order_id_for
from alpaca_investor.halt import HaltSwitch
from alpaca_investor.ledger import OrderLedger

ET = timezone(timedelta(hours=-5))
NOW = datetime(2026, 12, 18, 10, 0, 5, tzinfo=ET)
TODAY = NOW.date()
CID = client_order_id_for("earlier")


def bars(closes, last=TODAY - timedelta(days=1)):
    n = len(closes)
    return [{"t": f"{last - timedelta(days=n - 1 - i)}T05:00:00Z", "c": D(str(c))}
            for i, c in enumerate(closes)]


UP = [100 + i * 0.1 for i in range(250)]  # last close about 125, above both averages
DOWN = UP[:-1] + [90]


def order(side="buy", qty="2", price="100", cid=CID, day="2026-12-17", **kw):
    at = f"{day}T15:00:00Z"
    return {"client_order_id": cid, "symbol": "AAPL", "side": side, "qty": qty, "filled_qty": qty,
            "filled_avg_price": price, "limit_price": price, "status": "filled",
            "submitted_at": at, "filled_at": at, **kw}


class FakeTransport:
    def __init__(self, closes=None, **kw):
        self.closes = closes or {}
        self.account = {"status": "ACTIVE", "cash": "100000", "multiplier": "1",
                        "shorting_enabled": False}
        self.clock = {"timestamp": NOW.isoformat(), "is_open": True,
                      "next_close": "2026-12-18T16:00:00-05:00"}
        self.positions, self.open, self.recent, self.fail = [], [], [], {}
        self.quote = {"bp": D("124.90"), "ap": D("125.00"), "t": "2026-12-18T15:00:04.123456789Z"}
        self.__dict__.update(kw)

    def _get(self, name, value):
        if name in self.fail:
            raise self.fail[name]
        return value

    def get_clock(self): return self._get("clock", self.clock)
    def get_account(self): return self._get("account", self.account)
    def list_positions(self): return self._get("positions", self.positions)
    def list_open_orders(self): return self.open
    def list_recent_orders(self): return self.recent
    def get_latest_quote(self, symbol): return self._get("quote", self.quote)

    def get_asset(self, symbol):
        return {"symbol": symbol, "tradable": True, "status": "active", "fractionable": True}

    def get_bars(self, symbol, timeframe, start):
        return self._get(f"bars {symbol}", bars(self.closes.get(symbol, [100] * 250)))

    def submit_order(self, payload):
        raise AssertionError("practice mode must never submit")


@pytest.fixture
def paths(tmp_path):
    return Paths(tmp_path)


def cycle(transport, paths):
    report = run_cycle(ReadOnlyBroker(transport), paths, now=lambda: NOW)
    return report, {d["symbol"]: d for d in report["decisions"]}


def own_aapl(paths, transport, qty="2", price="100"):
    OrderLedger(paths.ledger).put(CID, {"state": "FILLED", "payload": {}})
    transport.recent = [order(qty=qty, price=price)]
    transport.positions = [{"symbol": "AAPL", "qty": qty, "market_value": "250"}]


# --- it cannot trade ------------------------------------------------------------


def test_the_bot_has_no_way_to_send_an_order():
    broker = ReadOnlyBroker(FakeTransport())
    assert not any("submit" in n or "cancel" in n for n in dir(broker))
    root = Path(__file__).resolve().parents[1]
    others = [f for f in (root / "src/alpaca_investor/bot").glob("*.py") if f.name != "trader.py"]
    for f in [*others, root / "scripts/run_bot.py"]:
        text = f.read_text(encoding="utf-8")
        assert "submit_order" not in text and "PaperBrokerAdapter" not in text, f.name


# --- strategy ---------------------------------------------------------------------


@pytest.mark.parametrize("closes,held,action,reason", [
    (UP, "0", "BUY", "UPTREND"),
    (UP, "2", "HOLD", "HOLDING_TREND_INTACT"),
    (DOWN, "2", "SELL", "CLOSE_BELOW_FAST_AVERAGE"),
    (DOWN, "0", "HOLD", "CLOSE_NOT_ABOVE_FAST_AVERAGE"),
    ([200] * 200 + [100] * 49 + [101], "0", "HOLD", "FAST_NOT_ABOVE_SLOW_AVERAGE"),
    (UP[:199], "0", "NO_DATA", "NOT_ENOUGH_HISTORY"),
    (UP[:-1] + [0], "0", "NO_DATA", "BAD_PRICE_HISTORY"),
])
def test_strategy(closes, held, action, reason):
    s = decide(bars(closes), D(held), TODAY, fast_days=50, slow_days=200)
    assert (s.action, s.reason) == (action, reason)


def test_todays_unfinished_bar_is_ignored():
    s = decide([*bars(UP), {"t": f"{TODAY}T05:00:00Z", "c": D("1")}], D("0"), TODAY,
               fast_days=50, slow_days=200)
    assert (s.action, s.close) == ("BUY", D("124.9"))


def test_old_or_jumbled_history_is_not_used():
    old = decide(bars(UP, TODAY - timedelta(days=6)), D("0"), TODAY, fast_days=50, slow_days=200)
    jumbled = decide(list(reversed(bars(UP))), D("0"), TODAY, fast_days=50, slow_days=200)
    assert (old.reason, jumbled.reason) == ("PRICE_HISTORY_STALE", "BAD_PRICE_HISTORY")


# --- broker replies to risk inputs ----------------------------------------------


def test_book_tracks_average_cost_loss_and_todays_proceeds():
    b = snap.build_book([order("sell", "1", "90", day="2026-12-18"), order("buy", "1", "120"),
                         order("buy", "1", "100", day="2026-12-16"),
                         order("buy", "5", "1", cid="web", day="2026-12-18")], TODAY, ET)
    assert b.qty == {"AAPL": D("1")}
    assert (b.realized_today, b.sale_proceeds_today) == (D("-20"), D("90"))
    assert b.orders_today == 2  # someone else's order counts, but is not in the book


@pytest.mark.parametrize("orders", [
    [order("sell")], [order(filled_avg_price=None)], [order(filled_qty=None)],
    [order(submitted_at="yesterday")]])
def test_unclear_fills_are_refused(orders):
    with pytest.raises(snap.BadReply):
        snap.build_book(orders, TODAY, ET)


def test_todays_sale_money_is_not_spendable():
    book = snap.Book(sale_proceeds_today=D("300"))
    a = snap.account_snapshot({"cash": "1000", "multiplier": "1", "shorting_enabled": False,
                               "status": "ACTIVE"}, book, True, NOW)
    assert a.settled_cash == D("700")


def test_missing_account_fields_stay_unknown():
    a = snap.account_snapshot({}, snap.Book(), True, NOW)
    assert (a.account_type.value, a.settled_cash, a.margin_enabled, a.shorting_enabled) == (
        "unknown", None, None, None)


def test_open_order_totals():
    o = order(qty="4", filled_qty="1", price="10")
    assert snap.open_order_totals([o, {**o, "side": "sell"}]) == ({"AAPL": D("30")}, {"AAPL": D("3")})
    assert snap.open_order_totals([{**o, "limit_price": None}]) == (None, None)


# --- full runs ---------------------------------------------------------------------


def test_unleveraged_margin_account_passes_every_check(paths):
    report, d = cycle(FakeTransport({"AAPL": UP}), paths)
    assert report["error"] is None and report["account_problems"] == []
    assert (d["AAPL"]["side"], d["AAPL"]["qty"], d["AAPL"]["limit_price"]) == ("buy", "7", "125.00")
    assert d["AAPL"]["failed_checks"] == []
    assert d["AAPL"]["would_send"] is True
    assert d["SPY"]["signal"] == "HOLD" and d["SPY"]["side"] is None


def test_leverage_and_shorting_are_blocked(paths):
    t = FakeTransport({"AAPL": UP})
    t.account.update(multiplier="2", shorting_enabled=True)
    assert {"MARGIN_NOT_CONFIRMED_DISABLED", "SHORTING_NOT_CONFIRMED_DISABLED"} <= set(
        cycle(t, paths)[1]["AAPL"]["failed_checks"])


def test_sell_of_a_position_the_bot_bought(paths):
    t = FakeTransport({"AAPL": DOWN})
    own_aapl(paths, t)
    report, d = cycle(t, paths)
    assert report["account_problems"] == []
    assert (d["AAPL"]["side"], d["AAPL"]["qty"], d["AAPL"]["limit_price"]) == ("sell", "2", "124.90")
    assert d["AAPL"]["failed_checks"] == []


def test_position_the_bot_did_not_buy_stops_trading(paths):
    t = FakeTransport({"MSFT": UP}, positions=[{"symbol": "AAPL", "qty": "1", "market_value": "9"}])
    report, d = cycle(t, paths)
    assert report["account_problems"] == ["POSITIONS_DO_NOT_MATCH_BOT_ORDERS"]
    assert "ACCOUNT_NOT_RECONCILED" in d["MSFT"]["failed_checks"]


def test_order_not_in_the_ledger_stops_trading(paths):
    t = FakeTransport({"MSFT": UP})
    own_aapl(paths, t)
    paths.ledger.unlink()
    assert cycle(t, paths)[0]["account_problems"] == ["ORDER_MISSING_FROM_LEDGER"]


@pytest.mark.parametrize("quote,code", [
    ({"bp": D("124.9"), "ap": D("125"), "t": "2026-12-18T14:59:00Z"}, "SYMBOL_HALTED_OR_UNKNOWN"),
    ({"bp": D("124.9"), "ap": 0, "t": "2026-12-18T15:00:04Z"}, "NO_USABLE_QUOTE"),
    ({"bp": D("124.9"), "ap": D("125")}, "BAD_TIMESTAMP"),
])
def test_bad_quotes_are_blocked(paths, quote, code):
    _, d = cycle(FakeTransport({"AAPL": UP}, quote=quote), paths)
    assert code in d["AAPL"]["failed_checks"] and d["AAPL"]["would_send"] is False


def test_halt_blocks_decisions(paths):
    HaltSwitch(paths.halt).trip("TEST")
    assert "TRADING_HALTED" in cycle(FakeTransport({"AAPL": UP}), paths)[1]["AAPL"]["failed_checks"]


@pytest.mark.parametrize("setup,error", [
    ({"fail": {"account": RuntimeError("secret detail")}}, "RuntimeError"),
    ({"positions": [{"symbol": "AAPL", "qty": "-1", "market_value": "-9"}]}, "POSITION_UNKNOWN"),
    ({"recent": [order()] * 100}, "ORDER_HISTORY_TOO_LONG_TO_CHECK"),
    ({"clock": {"timestamp": "2026-12-18T10:05:00-05:00", "is_open": True}}, "COMPUTER_CLOCK_IS_OFF"),
])
def test_account_level_problem_means_no_decisions(paths, setup, error):
    report, d = cycle(FakeTransport({"AAPL": UP}, **setup), paths)
    assert (report["error"], d) == (error, {})


def test_one_symbols_failure_does_not_stop_the_others(paths):
    _, d = cycle(FakeTransport({"AAPL": UP}, fail={"bars SPY": RuntimeError("x")}), paths)
    assert (d["SPY"]["signal"], d["SPY"]["reason"]) == ("NO_DATA", "RuntimeError")
    assert d["AAPL"]["side"] == "buy"


def test_limits_cover_the_whole_run(paths, monkeypatch):
    t = FakeTransport({s: UP for s in SETTINGS.symbols})
    t.account["cash"] = "2000"  # enough for two orders of about $884, not three
    _, d = cycle(t, paths)
    assert [d[s]["would_send"] for s in SETTINGS.symbols] == [True, True, False, False]
    assert d["AAPL"]["failed_checks"] == ["INSUFFICIENT_SETTLED_CASH"]


# --- schedule -----------------------------------------------------------------------


@pytest.mark.parametrize("at,is_open,last,due", [
    ("09:59:59", True, None, False), ("10:00:00", True, None, True),
    ("15:29:00", True, None, True), ("15:31:00", True, None, False),
    ("10:00:00", False, None, False), ("10:00:00", None, None, False),
    ("11:00:00", True, "2026-12-18", False), ("11:00:00", True, "2026-12-17", True),
])
def test_is_due(at, is_open, last, due):
    clock = {"timestamp": f"2026-12-18T{at}-05:00", "is_open": is_open,
             "next_close": "2026-12-18T16:00:00-05:00"}
    assert is_due(clock, last) is due


def test_runs_once_a_day_even_after_a_restart(paths):
    said = []
    for _ in range(2):
        bot = Bot(ReadOnlyBroker(FakeTransport({"AAPL": UP})), paths, now=lambda: NOW, say=said.append)
        bot.tick()
        bot.tick()
    events = [json.loads(line) for line in paths.journal.read_text().splitlines()]
    assert len(events) == 1
    status = json.loads(paths.status.read_text())
    assert (status["mode"], status["last_run_date"]) == ("practice", "2026-12-18")
    assert "no orders sent" in said[0]


def test_status_says_stopped_after_a_single_run_or_ctrl_c(paths):
    bot = Bot(ReadOnlyBroker(FakeTransport()), paths, now=lambda: NOW, say=lambda _: None)
    beat = lambda: json.loads(paths.status.read_text())["heartbeat"]  # noqa: E731
    bot.decide_now(scheduled=False)
    assert beat() is None

    def ctrl_c(_seconds):
        assert beat() == NOW.isoformat()
        raise KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        bot.run_forever(sleep=ctrl_c)
    assert beat() is None


def test_failed_run_is_retried_later_not_every_minute(paths):
    clock = [NOW]
    t = FakeTransport({"AAPL": UP}, fail={"account": RuntimeError("x")})
    bot = Bot(ReadOnlyBroker(t), paths, now=lambda: clock[0], say=lambda _: None)
    bot.tick()
    bot.tick()
    assert len(paths.journal.read_text().splitlines()) == 1
    t.fail = {}
    clock[0] += timedelta(minutes=5)
    t.clock["timestamp"] = clock[0].isoformat()
    bot.tick()
    assert json.loads(paths.status.read_text())["last_run_date"] == "2026-12-18"


def test_clock_failure_does_not_stop_the_bot(paths):
    said = []
    bot = Bot(ReadOnlyBroker(FakeTransport(fail={"clock": RuntimeError("x")})), paths,
              now=lambda: NOW, say=said.append)
    bot.tick()
    bot.tick()
    assert len(said) == 1 and "market clock" in said[0]


def test_approved_settings():
    lim = SETTINGS.limits
    assert SETTINGS.symbols == ("SPY", "QQQ", "AAPL", "MSFT")
    assert (lim.max_order_value, lim.max_position_value, lim.max_total_exposure,
            lim.max_orders_per_day, lim.max_daily_realized_loss) == (
        D("1000"), D("2000"), D("10000"), 5, D("200"))
    assert date.fromisoformat("2026-12-18") == TODAY
