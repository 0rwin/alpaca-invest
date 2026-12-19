"""Tests for paper_setup: env file loading, transport wiring and the read-only check."""
from __future__ import annotations

import io
import json

import pytest

from alpaca_investor.cli_transport import PINNED_CLI_VERSION, CliRefused, CompletedRun
from alpaca_investor.paper_setup import (
    build_paper_transport,
    load_env_file,
    main,
    resolve_cli_binary,
    run_check,
)

SECRET = "paper-secret-not-real"


class Runner:
    def __init__(self, account=None, clock=None, fail=None):
        self.argvs = []
        self.account = account or {"status": "ACTIVE", "account_number": "PA999", "cash": "100",
                                   "multiplier": "1", "shorting_enabled": False}
        self.clock = clock or {"is_open": False}
        self.fail = fail

    def __call__(self, argv, *, env, cwd, timeout):
        self.argvs.append(argv[1:])
        if argv[1:] == ["version"]:
            return CompletedRun(0, PINNED_CLI_VERSION + "\n", "")
        if self.fail:
            return self.fail
        body = self.account if argv[1:3] == ["account", "get"] else self.clock
        return CompletedRun(0, json.dumps(body), "")


@pytest.fixture
def binary(tmp_path):
    b = tmp_path / "alpaca"
    b.write_text("")
    return str(b)


@pytest.fixture
def env(binary):
    return {"ALPACA_PAPER_API_KEY": "PKPAPER", "ALPACA_PAPER_SECRET_KEY": SECRET,
            "ALPACA_CLI_BIN": binary}


def test_env_file_loads_allowed_keys(tmp_path):
    f = tmp_path / ".env"
    f.write_text('# c\nexport ALPACA_PAPER_API_KEY="PK1"\nALPACA_PAPER_SECRET_KEY=s\n\n')
    assert load_env_file(f) == {"ALPACA_PAPER_API_KEY": "PK1", "ALPACA_PAPER_SECRET_KEY": "s"}


@pytest.mark.parametrize("line", ["TRADING_MODE=live", "ALPACA_LIVE_TRADE=true",
                                  "ALPACA_API_KEY=x", "ALPACA_PROFILE=prod"])
def test_env_file_refuses_other_keys(tmp_path, line):
    f = tmp_path / ".env"
    f.write_text(line + "\n")
    with pytest.raises(CliRefused, match="NOT_ALLOWED"):
        load_env_file(f)


def test_env_file_bad_line_does_not_echo_value(tmp_path):
    f = tmp_path / ".env"
    f.write_text(SECRET + "\n")
    with pytest.raises(CliRefused) as info:
        load_env_file(f)
    assert SECRET not in str(info.value)


def test_env_example_has_only_allowed_keys():
    from pathlib import Path
    example = Path(__file__).resolve().parents[1] / ".env.example"
    assert load_env_file(example) == {"ALPACA_PAPER_API_KEY": "", "ALPACA_PAPER_SECRET_KEY": ""}


def test_missing_binary(tmp_path):
    with pytest.raises(CliRefused, match="NOT_FOUND"):
        resolve_cli_binary({"ALPACA_CLI_BIN": str(tmp_path / "nope")})


def test_build_refuses_live(env):
    from alpaca_investor.config import StartupRefused
    with pytest.raises(StartupRefused):
        build_paper_transport(dict(env, TRADING_MODE="live"), runner=Runner())


def test_check_ok_prints_no_secrets(env):
    out = io.StringIO()
    runner = Runner()
    assert run_check(env, out=out, runner=runner) == 0
    text = out.getvalue()
    assert "OK:" in text and "No orders were placed." in text
    assert "multiplier: 1" in text
    assert SECRET not in text and "PA999" not in text
    assert all(a[0] in ("version", "account", "clock") for a in runner.argvs)


def test_check_missing_keys(env):
    out = io.StringIO()
    assert run_check(dict(env, ALPACA_PAPER_SECRET_KEY=""), out=out, runner=Runner()) == 1
    assert "PAPER_CREDENTIALS_MISSING" in out.getvalue()


def test_check_auth_failure(env):
    out = io.StringIO()
    fail = CompletedRun(2, "", json.dumps({"error": "unauthorized", "code": 0, "status": 401}))
    assert run_check(env, out=out, runner=Runner(fail=fail)) == 1
    assert "check the paper keys" in out.getvalue()


def test_main_bad_env_file(tmp_path, capsys):
    f = tmp_path / ".env"
    f.write_text("TRADING_MODE=live\n")
    assert main(["--env-file", str(f)]) == 1
    assert "NOT_ALLOWED" in capsys.readouterr().out
