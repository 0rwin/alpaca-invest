"""Paper bot order sending, against a pretend broker. Nothing here reaches Alpaca."""
from __future__ import annotations

import importlib.util
import json
import sys
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal as D
from pathlib import Path

import pytest

from alpaca_investor.bot.practice import Bot, ReadOnlyBroker, run_cycle, single_instance
from alpaca_investor.bot.settings import SETTINGS
from alpaca_investor.bot.trader import (
    OrderSender, mark_never_arrived, review_before_clearing, trip_halt, unfinished)
from alpaca_investor.broker import BrokerTimeout
from alpaca_investor.config import StartupRefused, resolve_startup_config
from alpaca_investor.halt import HaltSwitch
from alpaca_investor.ledger import OrderLedger

from test_bot_practice import DOWN, NOW, UP, FakeTransport, own_aapl, paths  # noqa: F401

ON = replace(SETTINGS, orders_enabled=True)
ROOT = Path(__file__).resolve().parents[1]


class Exchange(FakeTransport):
    """Keeps orders and positions consistent, like the real broker should."""

    def __init__(self, closes=None, reply="filled", **kw):
        super().__init__(closes, **kw)
        self.reply, self.sent, self.hook = reply, [], None

    def submit_order(self, payload):
        self.sent.append(payload)
        if self.hook:
            self.hook()
        if self.reply == "lost":
            raise BrokerTimeout("x")
        status = "new" if self.reply == "timeout" else self.reply
        filled = {"filled": payload["qty"], "partially_filled": "1"}.get(status, "0")
        o = {**payload, "id": "b1", "status": status, "filled_qty": filled,
             "filled_avg_price": payload["limit_price"] if filled != "0" else None,
             "submitted_at": NOW.isoformat(), "filled_at": NOW.isoformat()}
        self.recent = [*self.recent, o]
        if status == "filled":
            self.fill(o)
        elif status != "rejected":
            self.open = [*self.open, o]
        if self.reply == "timeout":
            raise BrokerTimeout("x")
        return o

    def fill(self, o):
        have = {p["symbol"]: D(p["qty"]) for p in self.positions}
        change = D(o["qty"]) if o["side"] == "buy" else -D(o["qty"])
        have[o["symbol"]] = have.get(o["symbol"], D("0")) + change
        self.positions = [{"symbol": s, "qty": str(q), "market_value": str(q * 125)}
                          for s, q in have.items() if q]

    def get_order_by_client_order_id(self, cid):
        if "lookup" in self.fail:
            raise self.fail["lookup"]
        return next((o for o in self.recent if o["client_order_id"] == cid), None)


def sender_for(t, paths, now=lambda: NOW):  # noqa: F811
    return OrderSender(resolve_startup_config({}), t, paths, ON, now, sleep=lambda _: None)


def trade(t, paths, sender=None):  # noqa: F811
    report = run_cycle(ReadOnlyBroker(t), paths, ON, lambda: NOW, sender or sender_for(t, paths))
    return report, {d["symbol"]: d for d in report["decisions"]}


def halted(paths):  # noqa: F811
    return HaltSwitch(paths.halt).reason


# --- switched off -------------------------------------------------------------------


def test_order_sending_is_switched_off(paths):  # noqa: F811
    assert SETTINGS.orders_enabled is False
    with pytest.raises(StartupRefused) as exc:
        OrderSender(resolve_startup_config({}), FakeTransport(), paths)
    assert exc.value.reasons == ("BOT_ORDERS_SWITCHED_OFF",)


def test_the_flag_alone_does_not_switch_it_on(monkeypatch, capsys):
    spec = importlib.util.spec_from_file_location("run_bot", ROOT / "scripts/run_bot.py")
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    monkeypatch.setattr(script, "build_paper_transport", lambda env: pytest.fail("reached broker"))
    assert script.main(["--send-orders"]) == 1
    assert "switched off" in capsys.readouterr().out


# --- sending ---------------------------------------------------------------------------


def test_buys_are_sent_once_and_recorded(paths):  # noqa: F811
    t = Exchange({"AAPL": UP, "MSFT": UP})
    _, d = trade(t, paths)
    assert [(o["symbol"], o["side"], o["qty"], o["limit_price"]) for o in t.sent] == [
        ("AAPL", "buy", "7", "125.00"), ("MSFT", "buy", "7", "125.00")]
    assert d["AAPL"]["sent"] == {"state": "FILLED", "reasons": []}
    assert halted(paths) is None
    events = [json.loads(x)["event"] for x in paths.audit.read_text().splitlines()]
    assert events[:2] == ["submit_intent", "submit_result"]
    trade(t, paths)  # run again the same day
    assert len(t.sent) == 2


def test_a_repeat_run_cannot_resend_a_cancelled_order(paths):  # noqa: F811
    t = Exchange({"AAPL": UP}, reply="canceled")
    trade(t, paths)
    _, d = trade(t, paths)
    assert len(t.sent) == 1
    assert "DUPLICATE_CLIENT_ORDER_ID" in d["AAPL"]["failed_checks"]


def test_sell_goes_first_and_its_money_is_not_reused(paths):  # noqa: F811
    t = Exchange({"AAPL": DOWN, "SPY": UP})
    own_aapl(paths, t)
    t.account["cash"] = "1000"
    _, d = trade(t, paths)
    assert [(o["symbol"], o["side"]) for o in t.sent] == [("AAPL", "sell")]
    assert "INSUFFICIENT_SETTLED_CASH" in d["SPY"]["failed_checks"]  # 1000 less 249.80


def test_practice_mode_sends_nothing_even_when_everything_passes(paths):  # noqa: F811
    t = Exchange({"AAPL": UP})
    report = run_cycle(ReadOnlyBroker(t), paths, now=lambda: NOW)
    assert any(d["would_send"] for d in report["decisions"]) and t.sent == []


@pytest.mark.parametrize("reply,reason", [
    ("timeout", "UNKNOWN_SUBMISSION_STATE"), ("lost", "UNKNOWN_SUBMISSION_STATE"),
    ("rejected", "BROKER_REJECTED"), ("partially_filled", "PARTIAL_FILL"),
    ("teleported", "UNRECOGNISED_BROKER_STATUS")])
def test_anything_unclear_halts_and_stops_the_next_order(paths, reply, reason):  # noqa: F811
    t = Exchange({"AAPL": UP, "MSFT": UP}, reply=reply)
    _, d = trade(t, paths)
    assert len(t.sent) == 1 and halted(paths) == reason
    assert "TRADING_HALTED" in d["MSFT"]["failed_checks"] and d["MSFT"]["sent"] is None


def test_halt_from_another_program_is_seen_at_once(paths):  # noqa: F811
    t = Exchange({"AAPL": UP, "MSFT": UP})
    t.hook = lambda: trip_halt(paths.halt, "STOPPED_BY_PERSON")
    trade(t, paths)
    assert len(t.sent) == 1 and halted(paths) == "STOPPED_BY_PERSON"


def test_changes_between_the_first_and_second_check_stop_the_order(paths):  # noqa: F811
    t = Exchange({"AAPL": UP})
    quotes = [t.quote, {**t.quote, "ap": D("120"), "bp": D("119.9")}]
    t.get_latest_quote = lambda s: quotes.pop(0)
    _, d = trade(t, paths)
    assert t.sent == [] and "LIMIT_PRICE_OUT_OF_BOUNDS" in d["AAPL"]["failed_checks"]


def test_market_closing_before_the_second_check_stops_the_order(paths):  # noqa: F811
    t = Exchange({"AAPL": UP})
    clocks = [t.clock, {**t.clock, "is_open": False}]
    t.get_clock = lambda: clocks.pop(0)
    _, d = trade(t, paths)
    assert t.sent == [] and d["AAPL"]["failed_checks"] == ["MARKET_NOT_OPEN"]


def test_unexplained_position_halts(paths):  # noqa: F811
    t = Exchange({"AAPL": UP}, positions=[{"symbol": "SPY", "qty": "1", "market_value": "9"}])
    trade(t, paths)
    assert t.sent == [] and halted(paths) == "ACCOUNT_DOES_NOT_MATCH_RECORDS"


def test_a_fill_landing_mid_read_is_read_again_not_halted(paths):  # noqa: F811
    t = Exchange({"MSFT": UP})
    own_aapl(paths, t)
    late, calls = t.positions, []
    t.list_positions = lambda: calls.append(1) or ([] if len(calls) == 1 else (
        late if len(calls) < 4 else t.positions))
    trade(t, paths)
    assert halted(paths) is None and len(t.sent) == 1


def test_failure_to_save_records_stops_sending(paths, monkeypatch):  # noqa: F811
    t = Exchange({"AAPL": UP, "MSFT": UP})
    monkeypatch.setattr(OrderLedger, "put", lambda *a: (_ for _ in ()).throw(OSError("disk full")))
    s = sender_for(t, paths)
    trade(t, paths, s)
    assert t.sent == [] and s.broken and halted(paths) == "ORDER_SENDING_FAILED"


def test_unsaveable_halt_still_blocks_this_bot(paths, monkeypatch):  # noqa: F811
    t = Exchange({"AAPL": UP, "MSFT": UP}, reply="rejected")
    monkeypatch.setattr(HaltSwitch, "_save", lambda *a: (_ for _ in ()).throw(OSError("locked")))
    s = sender_for(t, paths)
    trade(t, paths, s)
    assert len(t.sent) == 1 and s.broken and s.blocked


# --- following up -------------------------------------------------------------------------


def test_open_order_is_followed_to_the_end(paths):  # noqa: F811
    t, clock = Exchange({"AAPL": UP}, reply="new"), [NOW]
    s = sender_for(t, paths, lambda: clock[0])
    trade(t, paths, s)
    (cid,) = unfinished(OrderLedger(paths.ledger))
    t.recent[0] = {**t.recent[0], "status": "filled", "filled_qty": "7"}
    s.follow_up()
    assert unfinished(OrderLedger(paths.ledger)) == [cid]  # too soon to ask again
    clock[0] += timedelta(minutes=5)
    s.follow_up()
    assert OrderLedger(paths.ledger).get(cid)["state"] == "FILLED" and halted(paths) is None


def test_timed_out_order_is_found_but_stays_halted_and_is_not_resent(paths):  # noqa: F811
    t = Exchange({"AAPL": UP}, reply="timeout")
    trade(t, paths)
    trade(t, paths)
    ledger = OrderLedger(paths.ledger)
    assert len(t.sent) == 1 and halted(paths) == "UNKNOWN_SUBMISSION_STATE"
    assert [ledger.get(c)["state"] for c in ledger.client_order_ids()] == ["ACCEPTED"]


def test_failed_follow_up_halts(paths):  # noqa: F811
    t = Exchange({"AAPL": UP}, reply="new")
    s = sender_for(t, paths)
    trade(t, paths, s)
    t.fail["lookup"] = RuntimeError("x")
    s.follow_up(force=True)
    assert halted(paths) == "RECONCILIATION_FAILED"


def test_bot_reports_sending_mode_and_halt(paths):  # noqa: F811
    t, said = Exchange({"AAPL": UP}, reply="rejected"), []
    bot = Bot(ReadOnlyBroker(t), paths, ON, lambda: NOW, said.append, sender_for(t, paths))
    bot.tick()
    bot.tick()
    assert len(t.sent) == 1
    assert json.loads(paths.status.read_text())["mode"] == "sending"
    assert "REJECTED" in said[0] and any("halted" in s for s in said[1:])


# --- clearing a halt ----------------------------------------------------------------------


def test_lost_order_can_be_resolved_by_a_person_but_never_resent(paths):  # noqa: F811
    t = Exchange({"AAPL": UP}, reply="lost")
    trade(t, paths)
    ledger = OrderLedger(paths.ledger)
    lost, blocking = review_before_clearing(ledger, t.get_order_by_client_order_id)
    assert (len(lost), blocking) == (1, [])
    mark_never_arrived(ledger, lost)
    HaltSwitch(paths.halt).clear(operator="test", note="test")
    _, d = trade(t, paths)
    assert len(t.sent) == 1 and halted(paths) is None
    assert "DUPLICATE_CLIENT_ORDER_ID" in d["AAPL"]["failed_checks"]


def test_partly_filled_order_blocks_clearing(paths):  # noqa: F811
    t = Exchange({"AAPL": UP}, reply="partially_filled")
    trade(t, paths)
    assert len(review_before_clearing(OrderLedger(paths.ledger), t.get_order_by_client_order_id)[1]) == 1


def test_only_one_bot_at_a_time():
    first = single_instance(0)
    with first:
        port = first.getsockname()[1]
        assert single_instance(port) is None


def test_only_a_person_at_a_terminal_can_clear(monkeypatch, capsys):
    spec = importlib.util.spec_from_file_location("halt_script", ROOT / "scripts/halt.py")
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False, raising=False)
    assert script.clear(None) == 1 and "person" in capsys.readouterr().out


def test_stop_command_blocks_a_bot_that_is_already_running(tmp_path, monkeypatch, capsys):
    spec = importlib.util.spec_from_file_location("halt_script", ROOT / "scripts/halt.py")
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    monkeypatch.setattr(script, "ROOT", tmp_path)
    where = script.Paths(tmp_path / "runtime")
    where.runtime.mkdir()
    t = Exchange({"AAPL": UP})
    sender = sender_for(t, where)
    assert script.main(["stop"]) == 0 and "HALTED" in capsys.readouterr().out
    _, d = trade(t, where, sender)
    assert t.sent == [] and "TRADING_HALTED" in d["AAPL"]["failed_checks"]
