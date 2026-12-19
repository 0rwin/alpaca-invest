"""CLAUDE.md §2.1, §2.2, §5, §10, §13: startup must refuse anything but paper."""
import pytest

from alpaca_investor.config import (
    PAPER_BASE_URL,
    StartupRefused,
    TradingMode,
    resolve_startup_config,
)


def test_unset_mode_defaults_to_paper():
    cfg = resolve_startup_config({})
    assert cfg.mode is TradingMode.PAPER
    assert cfg.broker_base_url == PAPER_BASE_URL
    assert cfg.securities_lending_enabled is False


def test_explicit_paper_is_accepted():
    cfg = resolve_startup_config({"TRADING_MODE": "paper"})
    assert cfg.mode is TradingMode.PAPER


@pytest.mark.parametrize("value", ["live", "LIVE", " live "])
def test_live_is_refused_with_reason(value):
    with pytest.raises(StartupRefused) as exc:
        resolve_startup_config({"TRADING_MODE": value})
    assert "LIVE_MODE_LOCKED" in exc.value.reasons


@pytest.mark.parametrize("value", ["Paper", "papers", "prod", "1", "true", "paper;live"])
def test_unrecognised_mode_is_refused(value):
    with pytest.raises(StartupRefused) as exc:
        resolve_startup_config({"TRADING_MODE": value})
    assert "UNRECOGNISED_TRADING_MODE" in exc.value.reasons


def test_non_paper_base_url_is_refused():
    with pytest.raises(StartupRefused) as exc:
        resolve_startup_config(
            {"TRADING_MODE": "paper", "ALPACA_BASE_URL": "https://api.alpaca.markets"}
        )
    assert "NON_PAPER_BROKER_URL" in exc.value.reasons


def test_explicit_paper_base_url_is_accepted():
    cfg = resolve_startup_config({"ALPACA_BASE_URL": PAPER_BASE_URL})
    assert cfg.broker_base_url == PAPER_BASE_URL


@pytest.mark.parametrize("value", ["true", "1", "yes", "TRUE", "maybe"])
def test_securities_lending_cannot_be_enabled(value):
    with pytest.raises(StartupRefused) as exc:
        resolve_startup_config({"SECURITIES_LENDING_ENABLED": value})
    assert "SECURITIES_LENDING_MUST_BE_DISABLED" in exc.value.reasons


def test_securities_lending_explicit_false_is_accepted():
    cfg = resolve_startup_config({"SECURITIES_LENDING_ENABLED": "false"})
    assert cfg.securities_lending_enabled is False


def test_all_failures_are_reported_together():
    with pytest.raises(StartupRefused) as exc:
        resolve_startup_config(
            {
                "TRADING_MODE": "live",
                "ALPACA_BASE_URL": "https://api.alpaca.markets",
                "SECURITIES_LENDING_ENABLED": "true",
            }
        )
    assert set(exc.value.reasons) >= {
        "LIVE_MODE_LOCKED",
        "NON_PAPER_BROKER_URL",
        "SECURITIES_LENDING_MUST_BE_DISABLED",
    }


def test_config_is_immutable():
    cfg = resolve_startup_config({})
    with pytest.raises(Exception):
        cfg.mode = TradingMode.LIVE  # type: ignore[misc]
