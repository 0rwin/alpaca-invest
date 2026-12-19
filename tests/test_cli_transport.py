"""Tests for the Alpaca CLI transport. A fake runner stands in for the binary."""
from __future__ import annotations

import json
import os
from decimal import Decimal
from pathlib import Path

import pytest
from conftest import NOW

from alpaca_investor.broker import (
    BrokerTimeout,
    PaperBrokerAdapter,
    SubmissionState,
    build_order_payload,
    client_order_id_for,
)
from alpaca_investor.cli_transport import (
    ALLOWED_COMMANDS,
    FORBIDDEN_EXAMPLES,
    PINNED_CLI_VERSION,
    AlpacaCliTransport,
    CliAuthError,
    CliError,
    CliMalformedOutput,
    CliRefused,
    CompletedRun,
    PaperCredentials,
    submit_argv,
)
from alpaca_investor.config import StartupConfig, TradingMode, resolve_startup_config

BIN = str(Path("/opt/alpaca/bin/alpaca").absolute())  # absolute on Windows too
KEY = "PKTESTKEY0000"
SECRET = "test-secret-value-not-real"


class FakeRunner:
    def __init__(self, *responses, version=PINNED_CLI_VERSION):
        self.calls: list[dict] = []
        self._version = version
        self._responses = list(responses)

    def __call__(self, argv, *, env, cwd, timeout):
        self.calls.append({"argv": list(argv), "env": dict(env), "cwd": cwd, "timeout": timeout})
        if argv[1:] == ["version"]:
            return CompletedRun(0, self._version + "\n", "")
        nxt = self._responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt

    @property
    def api_calls(self):
        return [c for c in self.calls if c["argv"][1:] != ["version"]]


def ok(obj) -> CompletedRun:
    return CompletedRun(0, json.dumps(obj), "")


def err(exit_code, status, code=0, message="boom") -> CompletedRun:
    return CompletedRun(exit_code, "", json.dumps(
        {"error": message, "code": code, "status": status, "hint": ""}))


@pytest.fixture
def paper_config():
    return resolve_startup_config({})


@pytest.fixture
def creds():
    return PaperCredentials(KEY, SECRET)


def make(paper_config, creds, tmp_path, runner):
    cfg = tmp_path / "cli-config"
    cfg.mkdir()
    return AlpacaCliTransport(paper_config, creds, BIN, runner=runner, config_dir=cfg)


@pytest.fixture
def approved_decision(proposal, account, market, portfolio, limits, system, now):
    from alpaca_investor.risk import evaluate_order
    d = evaluate_order(proposal=proposal, client_order_id=client_order_id_for(proposal.proposal_id),
                       account=account, market=market, portfolio=portfolio, limits=limits,
                       system=system, now=now)
    assert d.approved, d.reasons
    return d


@pytest.fixture
def payload(proposal):
    return build_order_payload(proposal, client_order_id_for(proposal.proposal_id))


def order_echo(payload, status="new", filled="0"):
    return {"id": "broker-1", "client_order_id": payload["client_order_id"],
            "symbol": payload["symbol"], "side": payload["side"], "qty": payload["qty"],
            "filled_qty": filled, "status": status, "limit_price": payload["limit_price"],
            "type": payload["type"], "time_in_force": payload["time_in_force"],
            "extended_hours": payload["extended_hours"]}


# -- construction / mode gate ------------------------------------------------

def test_refuses_non_paper_mode(creds, tmp_path):
    live = StartupConfig(mode=TradingMode.LIVE, broker_base_url="https://api.alpaca.markets")
    with pytest.raises(PermissionError):
        AlpacaCliTransport(live, creds, BIN, runner=FakeRunner(), config_dir=tmp_path)


def test_refuses_relative_binary_path(paper_config, creds, tmp_path):
    with pytest.raises(CliRefused, match="ABSOLUTE"):
        AlpacaCliTransport(paper_config, creds, "alpaca", runner=FakeRunner(),
                           config_dir=tmp_path)


def test_refuses_version_mismatch(paper_config, creds, tmp_path):
    with pytest.raises(CliRefused, match="CLI_VERSION_MISMATCH"):
        make(paper_config, creds, tmp_path, FakeRunner(version="v0.0.17"))


def test_refuses_non_empty_config_dir(paper_config, creds, tmp_path):
    (tmp_path / "profiles").mkdir()
    with pytest.raises(CliRefused, match="CONFIG_DIR_NOT_EMPTY"):
        AlpacaCliTransport(paper_config, creds, BIN, runner=FakeRunner(), config_dir=tmp_path)


def test_missing_credentials_refused():
    with pytest.raises(CliRefused, match="PAPER_CREDENTIALS_MISSING"):
        PaperCredentials.from_env({"ALPACA_API_KEY": KEY, "ALPACA_SECRET_KEY": SECRET})


def test_credentials_never_in_repr(creds):
    assert SECRET not in repr(creds) and KEY not in repr(creds)
    assert SECRET not in str(creds)


def test_default_config_dir_is_private_temp(paper_config, creds):
    runner = FakeRunner()
    AlpacaCliTransport(paper_config, creds, BIN, runner=runner)
    assert "alpaca-cli-" in runner.calls[0]["env"]["ALPACA_CONFIG_DIR"]


# -- subprocess environment ---------------------------------------------------

def test_env_is_built_from_scratch_and_forces_paper(paper_config, creds, tmp_path, monkeypatch):
    monkeypatch.setenv("ALPACA_LIVE_TRADE", "true")
    monkeypatch.setenv("ALPACA_PROFILE", "prod")
    monkeypatch.setenv("ALPACA_DEBUG", "1")
    runner = FakeRunner(ok({"is_open": True}))
    t = make(paper_config, creds, tmp_path, runner)
    t.get_clock()
    for call in runner.calls:
        env = call["env"]
        assert env["ALPACA_LIVE_TRADE"] == "false"
        assert "ALPACA_PROFILE" not in env
        assert "ALPACA_DEBUG" not in env and "ALPACA_VERBOSE" not in env
        assert "ALPACA_TRACE" not in env
        assert env["ALPACA_CONFIG_DIR"] == str(tmp_path / "cli-config")
        assert env["HOME"] == env["ALPACA_CONFIG_DIR"]
        assert env["ALPACA_API_KEY"] == KEY


def test_credentials_never_in_argv(paper_config, creds, tmp_path, payload):
    runner = FakeRunner(ok(order_echo(payload)))
    make(paper_config, creds, tmp_path, runner).submit_order(payload)
    for call in runner.calls:
        joined = " ".join(call["argv"])
        assert SECRET not in joined and KEY not in joined
        assert "--profile" not in joined and "--debug" not in joined
        assert "--verbose" not in joined and "--trace" not in joined


def test_api_calls_carry_http_timeout(paper_config, creds, tmp_path):
    runner = FakeRunner(ok([]))
    make(paper_config, creds, tmp_path, runner).list_positions()
    assert runner.api_calls[0]["argv"][-1] == "--timeout=10"


# -- command allowlist --------------------------------------------------------

def test_forbidden_commands_not_in_allowlist():
    for cmd in FORBIDDEN_EXAMPLES:
        assert cmd not in ALLOWED_COMMANDS


@pytest.mark.parametrize("cmd", FORBIDDEN_EXAMPLES)
def test_internal_runner_refuses_forbidden_commands(paper_config, creds, tmp_path, cmd):
    runner = FakeRunner()
    t = make(paper_config, creds, tmp_path, runner)
    with pytest.raises(CliRefused, match="COMMAND_NOT_ALLOWED"):
        t._run(list(cmd), api=True)
    assert runner.api_calls == []


def test_no_public_method_runs_arbitrary_commands():
    public = {n for n in dir(AlpacaCliTransport) if not n.startswith("_")}
    assert public == {"submit_order", "get_order_by_client_order_id", "list_recent_orders", "get_account",
                      "get_latest_quote", "get_bars",
                      "get_clock", "get_asset", "list_positions", "list_open_orders"}


# -- order submission policy --------------------------------------------------

def test_submit_argv_maps_payload_exactly(payload):
    argv = submit_argv(payload)
    assert argv == [
        "order", "submit", "--symbol=AAPL", "--side=buy", "--qty=0.5", "--type=limit",
        "--limit-price=100.00", "--time-in-force=day",
        f"--client-order-id={payload['client_order_id']}",
    ]


@pytest.mark.parametrize("field,value,reason", [
    ("type", "market", "ONLY_LIMIT_ORDERS"),
    ("type", "stop", "ONLY_LIMIT_ORDERS"),
    ("time_in_force", "gtc", "ONLY_DAY_TIME_IN_FORCE"),
    ("extended_hours", True, "EXTENDED_HOURS_DISABLED"),
    ("side", "sell_short", "INVALID_SIDE"),
    ("symbol", "--profile=prod", "INVALID_SYMBOL"),
    ("symbol", "aapl", "INVALID_SYMBOL"),
    ("symbol", "AAPL --live", "INVALID_SYMBOL"),
    ("qty", "-1", "INVALID_QTY"),
    ("qty", "0", "INVALID_QTY"),
    ("qty", "1e3", "INVALID_QTY"),
    ("qty", "NaN", "INVALID_QTY"),
    ("limit_price", "None", "INVALID_LIMIT_PRICE"),
    ("limit_price", "0.00", "INVALID_LIMIT_PRICE"),
    ("client_order_id", "my-own-id", "INVALID_CLIENT_ORDER_ID"),
])
def test_submit_refuses_out_of_policy_orders(paper_config, creds, tmp_path, payload,
                                             field, value, reason):
    bad = dict(payload, **{field: value})
    runner = FakeRunner()
    t = make(paper_config, creds, tmp_path, runner)
    with pytest.raises(CliRefused, match=reason):
        t.submit_order(bad)
    assert runner.api_calls == []


@pytest.mark.parametrize("extra", ["notional", "order_class", "legs", "position_intent",
                                   "take_profit", "stop_loss", "stop_price"])
def test_submit_refuses_extra_fields(payload, extra):
    with pytest.raises(CliRefused, match="UNEXPECTED_ORDER_FIELDS"):
        submit_argv(dict(payload, **{extra: "x"}))


def test_submit_returns_order(paper_config, creds, tmp_path, payload):
    runner = FakeRunner(ok(order_echo(payload)))
    order = make(paper_config, creds, tmp_path, runner).submit_order(payload)
    assert order["client_order_id"] == payload["client_order_id"]


def test_submit_timeout_raises_broker_timeout(paper_config, creds, tmp_path, payload):
    runner = FakeRunner(BrokerTimeout("slow"))
    with pytest.raises(BrokerTimeout):
        make(paper_config, creds, tmp_path, runner).submit_order(payload)


def test_submit_error_carries_status_not_text(paper_config, creds, tmp_path, payload):
    runner = FakeRunner(err(1, 403, 40310000, message=f"key {SECRET} insufficient"))
    with pytest.raises(CliError) as info:
        make(paper_config, creds, tmp_path, runner).submit_order(payload)
    assert info.value.http_status == 403
    assert SECRET not in str(info.value)


def test_auth_error(paper_config, creds, tmp_path):
    runner = FakeRunner(err(2, 401))
    with pytest.raises(CliAuthError):
        make(paper_config, creds, tmp_path, runner).get_account()


@pytest.mark.parametrize("stdout", ["", "not json", "Update available", "[1,2]"])
def test_malformed_submit_output(paper_config, creds, tmp_path, payload, stdout):
    runner = FakeRunner(CompletedRun(0, stdout, ""))
    with pytest.raises(CliMalformedOutput):
        make(paper_config, creds, tmp_path, runner).submit_order(payload)


# -- order lookup -------------------------------------------------------------

def test_lookup_404_is_none(paper_config, creds, tmp_path, payload):
    runner = FakeRunner(err(1, 404, 40410000))
    t = make(paper_config, creds, tmp_path, runner)
    assert t.get_order_by_client_order_id(payload["client_order_id"]) is None


def test_lookup_other_errors_raise(paper_config, creds, tmp_path, payload):
    runner = FakeRunner(err(1, 500))
    with pytest.raises(CliError):
        make(paper_config, creds, tmp_path, runner).get_order_by_client_order_id(
            payload["client_order_id"])


def test_lookup_unparseable_error_raises(paper_config, creds, tmp_path, payload):
    runner = FakeRunner(CompletedRun(1, "", "panic: something"))
    with pytest.raises(CliError):
        make(paper_config, creds, tmp_path, runner).get_order_by_client_order_id(
            payload["client_order_id"])


def test_lookup_refuses_foreign_client_order_id(paper_config, creds, tmp_path):
    runner = FakeRunner()
    with pytest.raises(CliRefused):
        make(paper_config, creds, tmp_path, runner).get_order_by_client_order_id("--all")
    assert runner.api_calls == []


# -- read-only reads ----------------------------------------------------------

def test_account_drops_account_number_and_uses_decimal(paper_config, creds, tmp_path):
    runner = FakeRunner(CompletedRun(
        0, '{"account_number": "PA123456", "status": "ACTIVE", "cash": 100.10}', ""))
    acct = make(paper_config, creds, tmp_path, runner).get_account()
    assert "account_number" not in acct
    assert acct["cash"] == Decimal("100.10")


def test_asset_symbol_validated(paper_config, creds, tmp_path):
    runner = FakeRunner(ok({"symbol": "AAPL", "tradable": True}))
    t = make(paper_config, creds, tmp_path, runner)
    assert t.get_asset("AAPL")["tradable"] is True
    assert runner.api_calls[0]["argv"][1:4] == ["asset", "get", "--symbol-or-asset-id=AAPL"]
    with pytest.raises(CliRefused):
        t.get_asset("BTC/USD")


def test_open_orders_query(paper_config, creds, tmp_path):
    runner = FakeRunner(ok([]))
    make(paper_config, creds, tmp_path, runner).list_open_orders()
    assert runner.api_calls[0]["argv"][1:5] == ["order", "list", "--status=open", "--limit=500"]


@pytest.mark.parametrize("method", ["get_account", "get_clock", "list_positions",
                                    "list_open_orders"])
def test_reads_reject_wrong_shape(paper_config, creds, tmp_path, method):
    wrong = ok({}) if method.startswith("list") else ok([])
    t = make(paper_config, creds, tmp_path, FakeRunner(wrong))
    with pytest.raises(CliMalformedOutput):
        getattr(t, method)()


def test_recent_orders_use_the_allowed_order_list_command(paper_config, creds, tmp_path):
    runner = FakeRunner(ok([{"symbol": "AAPL"}]))
    assert make(paper_config, creds, tmp_path, runner).list_recent_orders() == [{"symbol": "AAPL"}]
    argv = runner.api_calls[0]["argv"][1:]
    assert argv[:4] == ["order", "list", "--status=all", "--limit=100"]
    assert tuple(argv[:2]) in ALLOWED_COMMANDS


def test_latest_quote(paper_config, creds, tmp_path):
    runner = FakeRunner(ok({"symbol": "AAPL", "quote": {"bp": 99.9, "ap": 100.1}}))
    quote = make(paper_config, creds, tmp_path, runner).get_latest_quote("AAPL")
    assert quote == {"bp": Decimal("99.9"), "ap": Decimal("100.1")}
    assert runner.api_calls[0]["argv"][1:5] == ["data", "latest-quote", "--symbol=AAPL", "--feed=iex"]


def test_bars(paper_config, creds, tmp_path):
    runner = FakeRunner(ok({"symbol": "AAPL", "bars": [{"c": 1.1}], "next_page_token": None}),
                        ok({"symbol": "AAPL", "bars": None}))
    t = make(paper_config, creds, tmp_path, runner)
    assert t.get_bars("AAPL", "1Day", "2026-01-01") == [{"c": Decimal("1.1")}]
    assert t.get_bars("AAPL", "5Min", "2026-12-18") == []
    argv = runner.api_calls[0]["argv"]
    assert argv[1:3] == ["data", "bars"]
    assert {"--feed=iex", "--adjustment=split", "--sort=asc"} <= set(argv)


@pytest.mark.parametrize("reply", [
    {"symbol": "MSFT", "quote": {}, "bars": []}, {"symbol": "AAPL", "quote": None, "bars": "x"},
    {"symbol": "AAPL", "bars": [1]}, {"symbol": "AAPL", "bars": [], "next_page_token": "more"}, []])
def test_bad_market_data_is_refused(paper_config, creds, tmp_path, reply):
    t = make(paper_config, creds, tmp_path, FakeRunner(ok(reply), ok(reply)))
    with pytest.raises(CliMalformedOutput):
        t.get_latest_quote("AAPL")
    with pytest.raises(CliMalformedOutput):
        t.get_bars("AAPL", "1Day", "2026-01-01")


@pytest.mark.parametrize("args", [
    ("--help", "1Day", "2026-01-01"), ("AAPL\n", "1Day", "2026-01-01"),
    ("AAPL", "1Min", "2026-01-01"), ("AAPL", "1Day", "2026-01-01 --feed=sip"), ("AAPL", "1Day", None)])
def test_bad_bar_requests_never_run(paper_config, creds, tmp_path, args):
    runner = FakeRunner()
    with pytest.raises(CliRefused):
        make(paper_config, creds, tmp_path, runner).get_bars(*args)
    assert runner.api_calls == []


def test_only_systemroot_is_forwarded_and_only_on_windows(paper_config, creds, tmp_path,
                                                         monkeypatch):
    monkeypatch.setenv("SYSTEMROOT", "C:/Windows")
    monkeypatch.setenv("ALPACA_LIVE_TRADE", "true")
    monkeypatch.setenv("SOME_PARENT_VALUE", "must-not-leak")
    env = make(paper_config, creds, tmp_path, FakeRunner())._env()
    own = {"ALPACA_API_KEY", "ALPACA_SECRET_KEY", "ALPACA_LIVE_TRADE", "ALPACA_CONFIG_DIR",
           "ALPACA_OUTPUT", "ALPACA_QUIET", "HOME", "PATH"}
    assert set(env) == own | ({"SYSTEMROOT"} if os.name == "nt" else set())
    assert env["ALPACA_LIVE_TRADE"] == "false"


# -- end to end with PaperBrokerAdapter ----------------------------------------

def _adapter(paper_config, transport, tmp_path):
    from alpaca_investor.audit import AuditLog
    from alpaca_investor.halt import HaltSwitch
    from alpaca_investor.ledger import OrderLedger
    return (PaperBrokerAdapter(paper_config, transport, OrderLedger(tmp_path / "ledger.json"),
                               HaltSwitch(tmp_path / "halt.json"),
                               AuditLog(tmp_path / "audit.jsonl"), clock=lambda: NOW),
            tmp_path / "audit.jsonl")


def test_adapter_submit_through_cli(paper_config, creds, tmp_path, proposal, approved_decision,
                                    payload):
    runner = FakeRunner(ok(order_echo(payload)))
    adapter, audit = _adapter(paper_config, make(paper_config, creds, tmp_path, runner), tmp_path)
    result = adapter.submit(proposal, approved_decision)
    assert result.state is SubmissionState.ACCEPTED
    assert SECRET not in audit.read_text() and KEY not in audit.read_text()


def test_adapter_cli_error_is_unknown_and_halts(paper_config, creds, tmp_path, proposal,
                                                approved_decision):
    runner = FakeRunner(err(1, 503))
    adapter, _ = _adapter(paper_config, make(paper_config, creds, tmp_path, runner), tmp_path)
    result = adapter.submit(proposal, approved_decision)
    assert result.state is SubmissionState.UNKNOWN
    assert len(runner.api_calls) == 1  # never resent by the app


def test_adapter_cli_timeout_then_reconcile(paper_config, creds, tmp_path, proposal,
                                            approved_decision, payload):
    runner = FakeRunner(BrokerTimeout("slow"), ok(order_echo(payload, status="filled",
                                                             filled="0.5")))
    adapter, _ = _adapter(paper_config, make(paper_config, creds, tmp_path, runner), tmp_path)
    first = adapter.submit(proposal, approved_decision)
    assert first.state is SubmissionState.UNKNOWN
    second = adapter.reconcile(first.client_order_id)
    assert second.state is SubmissionState.FILLED
    assert runner.api_calls[1]["argv"][1:3] == ["order", "get-by-client-id"]
