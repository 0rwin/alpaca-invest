"""Checks against the real Alpaca CLI binary. No orders are sent.

Skipped unless ALPACA_CLI_BIN points at an installed binary, for example:
    go install github.com/alpacahq/cli/cmd/alpaca@v0.0.16
    ALPACA_CLI_BIN=$(go env GOPATH)/bin/alpaca python -m pytest tests/test_cli_binary.py

Uses fake credentials only. `--dry-run` prints the request body without
submitting, so the argv mapping can be checked without touching the broker.
"""
from __future__ import annotations

import json
import os
import subprocess

import pytest

from alpaca_investor.broker import build_order_payload, client_order_id_for
from alpaca_investor.cli_transport import AlpacaCliTransport, PaperCredentials, submit_argv
from alpaca_investor.config import resolve_startup_config

BIN = os.environ.get("ALPACA_CLI_BIN")
pytestmark = pytest.mark.skipif(not BIN, reason="ALPACA_CLI_BIN not set")

FAKE = PaperCredentials("PKFAKEFORTESTS", "fake-secret-for-tests")


@pytest.fixture
def transport(tmp_path):
    cfg = tmp_path / "cli"
    cfg.mkdir()
    return AlpacaCliTransport(resolve_startup_config({}), FAKE, BIN, config_dir=cfg)


def _run(transport, args):
    return subprocess.run([BIN, *args], env=transport._env(), cwd=transport._config_dir,
                          capture_output=True, text=True, timeout=60)


def test_pinned_version_matches_binary(transport):
    assert transport is not None  # constructor checks the version


def test_dry_run_body_matches_payload(transport, proposal):
    payload = build_order_payload(proposal, client_order_id_for(proposal.proposal_id))
    proc = _run(transport, [*submit_argv(payload), "--dry-run"])
    assert proc.returncode == 0, proc.stderr
    body = json.loads(proc.stdout)
    expected = {k: v for k, v in payload.items() if k != "extended_hours"}
    assert body == expected  # extended_hours false is the CLI default and is omitted


def test_env_routes_to_paper(transport, monkeypatch):
    monkeypatch.setenv("ALPACA_LIVE_TRADE", "true")  # parent env must not leak in
    proc = _run(transport, ["doctor"])
    assert "Trading:  https://paper-api.alpaca.markets" in proc.stdout
    assert "active profile: paper" in proc.stdout
    assert "api.alpaca.markets\n" not in proc.stdout.replace("paper-api.alpaca.markets", "")
