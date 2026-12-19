"""The Orders page's endpoint."""
from __future__ import annotations

import json

import pytest

from alpaca_investor.broker import BrokerTimeout, client_order_id_for
from alpaca_investor.dashboard import broker_service
from alpaca_investor.dashboard.local_http import ApiError

ORDER = {"id": "order-uuid", "client_order_id": client_order_id_for("prop-1"), "symbol": "AAPL",
         "side": "buy", "type": "limit", "time_in_force": "day", "qty": "0.5", "notional": None,
         "filled_qty": "0", "filled_avg_price": None, "limit_price": "100.10", "status": "new",
         "submitted_at": "2026-12-18T15:00:00Z", "brand_new_field": "surprise"}


class FakeTransport:
    def __init__(self, open_orders=(), recent=()):
        self.replies, self.calls = {"open": open_orders, "all": recent}, []

    def _list(self, which):
        self.calls.append(which)
        reply = self.replies[which]
        if isinstance(reply, Exception):
            raise reply
        return list(reply) if isinstance(reply, tuple) else reply

    def list_open_orders(self):
        return self._list("open")

    def list_recent_orders(self):
        return self._list("all")

    def _unused(self, *_):
        raise AssertionError("the Orders page only lists orders")

    get_account = get_clock = list_positions = submit_order = _unused


def fetch(tmp_path, transport, query):
    routes = broker_service.make_routes(transport, tmp_path / "halt.json")
    return routes[("GET", "/api/broker/orders")](query, {})["orders"]


def test_open_and_recent_are_separate_reads(tmp_path):
    t = FakeTransport(open_orders=[ORDER], recent=[{**ORDER, "status": "filled"}, ORDER])
    assert [r["status"] for r in fetch(tmp_path, t, {"status": "open"})["data"]["rows"]] == ["new"]
    assert [r["status"] for r in fetch(tmp_path, t, {"status": "all"})["data"]["rows"]] == [
        "filled", "new"]
    assert t.calls == ["open", "all"]


@pytest.mark.parametrize("query", [{}, {"status": "closed"}, {"status": "open --limit=1"}])
def test_other_filters_are_refused(tmp_path, query):
    t = FakeTransport()
    with pytest.raises(ApiError, match="INVALID_ORDER_STATUS"):
        fetch(tmp_path, t, query)
    assert t.calls == []


def test_row_contents(tmp_path):
    row = fetch(tmp_path, FakeTransport([ORDER]), {"status": "open"})["data"]["rows"][0]
    assert row["placed_here"] is True
    assert (row["limit_price"], row["qty"], row["filled_avg_price"]) == ("100.10", "0.5", None)
    text = json.dumps(row)
    for hidden in ("order-uuid", "client_order_id", "aiv1-", "surprise"):
        assert hidden not in text


@pytest.mark.parametrize("cid,expected", [("someone-else", False), (None, None), (5, None)])
def test_orders_from_elsewhere_are_marked(tmp_path, cid, expected):
    t = FakeTransport([{**ORDER, "client_order_id": cid}])
    assert fetch(tmp_path, t, {"status": "open"})["data"]["rows"][0]["placed_here"] is expected


def test_a_full_page_says_there_may_be_more(tmp_path):
    few = fetch(tmp_path, FakeTransport(recent=[ORDER]), {"status": "all"})["data"]
    full = fetch(tmp_path, FakeTransport(recent=[ORDER] * 100), {"status": "all"})["data"]
    assert (few["may_have_more"], full["may_have_more"]) == (False, True)


@pytest.mark.parametrize("reply,code", [
    (BrokerTimeout("x"), "ALPACA_TIMEOUT"),
    ({"not": "a list"}, "ALPACA_UNEXPECTED_REPLY"),
    ([{"status": "new"}], "ALPACA_UNEXPECTED_REPLY"),  # no symbol
    ([{"symbol": "AAPL"}], "ALPACA_UNEXPECTED_REPLY"),  # no status
])
def test_failures_show_no_rows(tmp_path, reply, code):
    assert fetch(tmp_path, FakeTransport(reply), {"status": "open"}) == {
        "data": None, "error": code}
