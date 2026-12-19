"""The Positions page's endpoint."""
from __future__ import annotations

import json
from decimal import Decimal

import pytest

from alpaca_investor.broker import BrokerTimeout
from alpaca_investor.dashboard import broker_service

AAPL = {"asset_id": "asset-uuid", "symbol": "AAPL", "side": "long", "qty": "0.3",
        "avg_entry_price": "100.10", "current_price": "110.11", "market_value": "33.033",
        "unrealized_pl": "3.003", "brand_new_field": "surprise"}
MSFT = {**AAPL, "symbol": "MSFT", "qty": "2", "avg_entry_price": "50", "current_price": "45",
        "market_value": "90", "unrealized_pl": "-10"}


class FakeTransport:
    def __init__(self, positions):
        self.positions, self.calls = positions, 0

    def list_positions(self):
        self.calls += 1
        if isinstance(self.positions, Exception):
            raise self.positions
        return self.positions

    def _unused(self, *_):
        raise AssertionError("the Positions page only lists positions")

    get_account = get_clock = submit_order = _unused
    list_open_orders = list_recent_orders = _unused


def fetch(tmp_path, positions):
    routes = broker_service.make_routes(FakeTransport(positions), tmp_path / "halt.json")
    return routes[("GET", "/api/broker/positions")]({}, {})["positions"]


def test_rows_and_totals(tmp_path):
    data = fetch(tmp_path, [AAPL, MSFT])["data"]
    first, second = data["rows"]
    assert first == {"symbol": "AAPL", "side": "long", "qty": "0.3", "avg_entry_price": "100.10",
                     "current_price": "110.11", "market_value": "33.033", "unrealized_pl": "3.003",
                     "unrealized_percent": "10.00"}
    assert second["unrealized_percent"] == "-10.00"
    assert data["total_market_value"] == "123.033"
    assert data["total_unrealized_pl"] == "-6.997"


def test_no_positions(tmp_path):
    assert fetch(tmp_path, []) == {
        "data": {"rows": [], "total_market_value": "0", "total_unrealized_pl": "0"}, "error": None}


def test_identifiers_and_new_fields_are_dropped(tmp_path):
    text = json.dumps(fetch(tmp_path, [AAPL]))
    assert "asset-uuid" not in text and "surprise" not in text


@pytest.mark.parametrize("bad", [None, "NaN", "oops"])
def test_unknown_value_makes_the_total_unknown(tmp_path, bad):
    data = fetch(tmp_path, [AAPL, {**MSFT, "market_value": bad}])["data"]
    assert data["total_market_value"] is None  # never a total that leaves a row out
    assert data["total_unrealized_pl"] == "-6.997"


@pytest.mark.parametrize("changes", [
    {"qty": "0"}, {"avg_entry_price": None}, {"unrealized_pl": "oops"}])
def test_percent_is_unknown_without_good_inputs(tmp_path, changes):
    assert fetch(tmp_path, [{**AAPL, **changes}])["data"]["rows"][0]["unrealized_percent"] is None


def test_decimals_stay_exact(tmp_path):
    row = fetch(tmp_path, [{**AAPL, "market_value": Decimal("0.10")}])["data"]["rows"][0]
    assert str(row["market_value"]) == "0.10"


@pytest.mark.parametrize("reply,code", [
    (BrokerTimeout("x"), "ALPACA_TIMEOUT"),
    (["not an object"], "ALPACA_UNEXPECTED_REPLY"),
    ([{"qty": "1"}], "ALPACA_UNEXPECTED_REPLY"),  # a row with no symbol
])
def test_failures_show_no_rows(tmp_path, reply, code):
    assert fetch(tmp_path, reply) == {"data": None, "error": code}


def test_open_tabs_share_one_read(tmp_path):
    t = FakeTransport([AAPL])
    route = broker_service.make_routes(t, tmp_path / "halt.json", clock=lambda: 5.0)[
        ("GET", "/api/broker/positions")]
    route({}, {})
    route({}, {})
    assert t.calls == 1
