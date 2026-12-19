"""Dashboard server and the Overview page's endpoints."""
from __future__ import annotations

import importlib.util
import json
import threading
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from alpaca_investor.broker import BrokerTimeout
from alpaca_investor.cli_transport import CliAuthError, CliError
from alpaca_investor.dashboard import broker_service
from alpaca_investor.dashboard.local_http import make_server
from alpaca_investor.halt import HaltSwitch

OVERVIEW, SYSTEM = "/api/broker/overview", "/api/broker/system"
CLEAN = {"id": "acct-uuid", "account_number": "PA999", "status": "ACTIVE", "currency": "USD",
         "cash": "100.10", "equity": "110.30", "last_equity": "100.00", "buying_power": "100.10",
         "multiplier": "1", "shorting_enabled": False, "trading_blocked": False,
         "account_blocked": False, "brand_new_field": "surprise"}


class FakeTransport:
    def __init__(self, account=None, account_fail=None, clock_fail=None):
        self.account = CLEAN if account is None else account
        self.account_fail, self.clock_fail, self.calls = account_fail, clock_fail, []

    def get_account(self):
        self.calls.append("account")
        if self.account_fail:
            raise self.account_fail
        return self.account

    def get_clock(self):
        self.calls.append("clock")
        if self.clock_fail:
            raise self.clock_fail
        return {"is_open": False, "next_open": "2026-12-21T09:30:00-05:00"}

    def list_positions(self):
        raise AssertionError("the Overview does not read positions or orders")

    list_open_orders = list_recent_orders = list_positions

    def submit_order(self, payload):
        raise AssertionError("the Overview must never submit orders")


@pytest.fixture
def serve(tmp_path):
    servers = []

    def start(transport, **kwargs):
        server = make_server(0, broker_service.make_routes(transport, tmp_path / "halt.json",
                                                           **kwargs))
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01},
                         daemon=True).start()
        servers.append(server)

        def call(path, method="GET", body=None, headers=None):
            h = {"X-Dashboard": "1", **(headers or {})}
            req = urllib.request.Request(
                f"http://127.0.0.1:{server.server_address[1]}{path}", method=method,
                data=None if body is None else json.dumps(body).encode(),
                headers={k: v for k, v in h.items() if v is not None})
            try:
                with urllib.request.urlopen(req, timeout=10) as r:
                    return r.status, json.load(r)
            except urllib.error.HTTPError as e:
                with e:
                    return e.code, json.load(e)
        return call

    yield start
    for s in servers:
        s.shutdown()
        s.server_close()


# --- local access only --------------------------------------------------------


def test_binds_to_this_computer_only():
    server = make_server(0, {})
    try:
        assert server.server_address[0] == "127.0.0.1"
    finally:
        server.server_close()


@pytest.mark.parametrize("headers,code", [
    ({"Host": "evil.example"}, "HOST_NOT_ALLOWED"),
    ({"Origin": "https://evil.example"}, "ORIGIN_NOT_ALLOWED"),
    ({"X-Dashboard": None}, "DASHBOARD_HEADER_MISSING"),
])
def test_other_sites_are_refused(serve, headers, code):
    t = FakeTransport()
    assert serve(t)(OVERVIEW, headers=headers) == (403, {"error": code})
    assert t.calls == []


def test_only_reads_exist(serve, tmp_path):
    routes = broker_service.make_routes(FakeTransport(), tmp_path / "halt.json")
    assert set(routes) == {
        ("GET", OVERVIEW), ("GET", SYSTEM), ("GET", "/api/broker/positions"),
        ("GET", "/api/broker/orders"), ("GET", "/api/broker/bot")}
    t = FakeTransport()
    assert serve(t)(OVERVIEW, method="POST", body={"symbol": "AAPL"})[0] == 404
    assert t.calls == []


# --- overview -------------------------------------------------------------------


def test_overview(serve):
    status, body = serve(FakeTransport())(OVERVIEW)
    assert status == 200
    account = body["account"]["data"]
    assert (account["cash"], account["equity"], account["buying_power"]) == (
        "100.10", "110.30", "100.10")
    assert account["day_pl"] == {"amount": "10.30", "percent": "10.30"}
    assert account["warnings"] == []
    assert body["market"]["data"]["is_open"] is False
    for hidden in ("acct-uuid", "PA999", "account_number", "surprise"):
        assert hidden not in json.dumps(body)


@pytest.mark.parametrize("changes,amount,percent", [
    ({"equity": "99.95"}, "-0.05", "-0.05"),
    ({"equity": "0.3", "last_equity": "0.1"}, "0.2", "200.00"),  # exact, no float error
    ({"last_equity": "0"}, "110.30", None),
    ({"last_equity": None}, None, None),
    ({"equity": "NaN"}, None, None),
])
def test_day_pl(changes, amount, percent):
    assert broker_service.day_pl({**CLEAN, **changes}) == {"amount": amount, "percent": percent}


def test_unknown_account_settings_are_warnings():
    assert broker_service.account_warnings({}) == [
        "ACCOUNT_NOT_ACTIVE", "MARGIN_NOT_CONFIRMED_OFF", "SHORTING_NOT_CONFIRMED_OFF",
        "BLOCKED_STATUS_NOT_CONFIRMED_CLEAR"]
    assert broker_service.account_warnings({**CLEAN, "multiplier": "2"}) == [
        "MARGIN_NOT_CONFIRMED_OFF"]


@pytest.mark.parametrize("fail,code", [
    (BrokerTimeout("x"), "ALPACA_TIMEOUT"),
    (CliAuthError(("account", "get"), 2, 401), "ALPACA_REJECTED_KEYS"),
    (CliError(("account", "get"), 1, 0), "ALPACA_UNREACHABLE"),
    (CliError(("account", "get"), 1, 500), "ALPACA_ERROR"),
    (RuntimeError("secret detail"), "ALPACA_UNEXPECTED_REPLY"),
])
def test_one_failed_read_is_a_short_code_and_keeps_the_other(serve, fail, code):
    _, body = serve(FakeTransport(account_fail=fail))(OVERVIEW)
    assert body["account"] == {"data": None, "error": code}
    assert body["market"]["error"] is None
    assert "secret detail" not in json.dumps(body)


def test_malformed_account_is_not_shown(serve):
    _, body = serve(FakeTransport(account=["not", "an", "object"]))(OVERVIEW)
    assert body["account"] == {"data": None, "error": "ALPACA_UNEXPECTED_REPLY"}


def test_money_from_the_cli_stays_exact(serve):
    _, body = serve(FakeTransport(account={**CLEAN, "cash": Decimal("0.10")}))(OVERVIEW)
    assert body["account"]["data"]["cash"] == "0.10"


def test_results_are_shared_briefly_then_refreshed(serve):
    now = [100.0]
    t = FakeTransport()
    call = serve(t, clock=lambda: now[0])
    call(OVERVIEW)
    call(OVERVIEW)
    assert t.calls.count("account") == 1
    now[0] += broker_service.CACHE_SECONDS
    call(OVERVIEW)
    assert t.calls.count("account") == 2


# --- system state ---------------------------------------------------------------


def test_system_shows_a_halt_set_by_another_program(serve, tmp_path):
    call = serve(FakeTransport())
    assert call(SYSTEM) == (200, {"mode": "paper", "halted": False, "halt_reason": None})
    HaltSwitch(tmp_path / "halt.json").trip("PARTIAL_FILL")
    assert call(SYSTEM) == (200, {"mode": "paper", "halted": True, "halt_reason": "PARTIAL_FILL"})


def test_unreadable_halt_state_counts_as_halted(serve, tmp_path):
    (tmp_path / "halt.json").write_text("{broken")
    assert serve(FakeTransport())(SYSTEM)[1]["halted"] is True


def test_bot_status(serve, tmp_path):
    call, path = serve(FakeTransport()), tmp_path / "bot-status.json"
    assert call("/api/broker/bot")[1] == {"running": False, "status": None, "error": None}
    now = datetime.now(timezone.utc)
    path.write_text(json.dumps({"heartbeat": now.isoformat()}))
    assert call("/api/broker/bot")[1]["running"] is True
    path.write_text(json.dumps({"heartbeat": (now - timedelta(minutes=10)).isoformat()}))
    assert call("/api/broker/bot")[1]["running"] is False
    path.write_text(json.dumps({"heartbeat": None}))
    assert call("/api/broker/bot")[1] == {
        "running": False, "status": {"heartbeat": None}, "error": None}
    path.write_text("{broken")
    assert call("/api/broker/bot")[1]["error"] == "BOT_STATUS_UNREADABLE"


# --- starting up ------------------------------------------------------------------


@pytest.fixture
def env_file(tmp_path):
    f = tmp_path / "keys.env"
    f.write_text("ALPACA_PAPER_API_KEY=PKFAKE\nALPACA_PAPER_SECRET_KEY=fake-not-real\n")
    return f


def test_service_refuses_live_mode(env_file, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("TRADING_MODE", "live")
    monkeypatch.setattr(broker_service, "make_server", lambda *a: pytest.fail("must not start"))
    assert broker_service.main(["--env-file", str(env_file), "--runtime-dir", str(tmp_path)]) == 1
    err = capsys.readouterr().err
    assert "LIVE_MODE_LOCKED" in err
    assert "fake-not-real" not in err


def test_launcher_refuses_before_starting_anything(monkeypatch, capsys):
    path = Path(__file__).resolve().parents[1] / "scripts" / "run_dashboard.py"
    spec = importlib.util.spec_from_file_location("run_dashboard", path)
    launcher = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(launcher)
    monkeypatch.setattr(launcher.subprocess, "Popen", lambda *a, **k: pytest.fail("must not start"))
    monkeypatch.setenv("TRADING_MODE", "live")
    assert launcher.main() == 1
    assert "LIVE_MODE_LOCKED" in capsys.readouterr().out


def test_launcher_notices_a_port_already_in_use():
    path = Path(__file__).resolve().parents[1] / "scripts" / "run_dashboard.py"
    spec = importlib.util.spec_from_file_location("run_dashboard", path)
    launcher = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(launcher)
    server = make_server(0, {})
    port = server.server_address[1]
    try:
        assert launcher.in_use(port) is True
    finally:
        server.server_close()
    assert launcher.in_use(port) is False
