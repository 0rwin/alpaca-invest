"""Paper-only Transport that drives the official Alpaca CLI (github.com/alpacahq/cli).

The CLI is built for agents and "every command executes immediately" with no
confirmation prompts. It can also liquidate a whole portfolio, cancel every
order, request short-sale locates, trade options and switch to live trading.
This module therefore wraps it in a closed allowlist (CLAUDE.md §2, §3, §6, §10):

- Only the fixed commands in ``ALLOWED_COMMANDS`` can ever be run. There is no
  generic "run this CLI command" method, and no natural-language input.
- Order submission accepts only a DAY limit order, regular hours, buy/sell, a
  positive decimal qty and limit price, and one of this app's client order IDs.
  Anything else is refused before the CLI is started.
- The subprocess gets a fresh environment built from scratch: paper
  credentials, ``ALPACA_LIVE_TRADE=false``, and an empty private config
  directory so no saved profile, OAuth token or ``live_trade`` profile setting
  can be picked up. The parent process environment is never forwarded, except
  ``SYSTEMROOT`` on Windows, which DNS lookups need and which holds no secret.
- Only an absolute binary path is accepted (no PATH lookup), and the binary's
  reported version must equal the pinned version, because the CLI is an alpha
  whose commands and output may change between releases.
- ``shell=False``, ``--flag=value`` argv form, and a regex on every value, so a
  value can never be read as another flag.
- Debug/verbose/trace output and profiles are never requested.
- A subprocess timeout raises ``BrokerTimeout``. ``PaperBrokerAdapter`` treats
  that, and every other exception from ``submit_order``, as
  UNKNOWN_SUBMISSION_STATE, halts, and never resends.
- Money in CLI output is parsed as ``Decimal``. ``account_number`` is dropped
  from account output so it cannot reach logs or prompts (§2.5).

Known CLI behaviour (checked against alpacahq/cli v0.0.16 source):
- The CLI itself retries HTTP 429/500/502/503/504 up to 3 times, including
  ``POST /v2/orders``. There is no flag to turn this off. The deterministic
  client order ID means a retried request carries the same ID, so the broker
  should refuse a second order (VERIFY_WITH_ALPACA_CURRENT_DOCS: that a reused
  client_order_id is rejected). A failed submit is still UNKNOWN + halt here.
- Errors are JSON on stderr ``{"error", "code", "status", "hint"}``; exit code
  2 means an authentication error.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Callable, Mapping, Optional, Sequence

from .broker import CLIENT_ORDER_ID_PREFIX, BrokerTimeout
from .config import StartupConfig, TradingMode

# The CLI version this module was checked against. Changing it is a reviewed change.
PINNED_CLI_VERSION = "v0.0.16"

RECENT_ORDER_LIMIT = 100

# Free market data is real time from the IEX exchange only, so it is always requested by
# name and never mixed with another feed. VERIFY_WITH_ALPACA_CURRENT_DOCS: entitlement.
DATA_FEED = "iex"
BAR_TIMEFRAMES = frozenset({"5Min", "1Day"})
BAR_LIMIT = 10000

# Every command this app may run. Nothing outside this set is ever executed.
ALLOWED_COMMANDS: frozenset[tuple[str, ...]] = frozenset(
    {
        ("version",),
        ("account", "get"),
        ("clock",),
        ("asset", "get"),
        ("position", "list"),
        ("order", "list"),
        ("order", "submit"),
        ("order", "get-by-client-id"),
        ("data", "latest-quote"),
        ("data", "bars"),
    }
)

# Commands this app must never run, kept for tests and reviewers. Not exhaustive:
# the allowlist above is what actually protects the account.
FORBIDDEN_EXAMPLES: tuple[tuple[str, ...], ...] = (
    ("position", "close-all"),
    ("position", "close"),
    ("order", "cancel-all"),
    ("order", "replace"),
    ("locate", "create"),
    ("option",),
    ("api",),
    ("profile", "login"),
    ("profile", "switch"),
    ("account", "config"),
    ("wallet",),
    ("update",),
    ("doctor",),
)

_SYMBOL_RE = re.compile(r"^[A-Z][A-Z0-9.]{0,9}$")
_DECIMAL_RE = re.compile(r"^[0-9]+(\.[0-9]+)?$")
_CID_RE = re.compile("^" + re.escape(CLIENT_ORDER_ID_PREFIX) + r"[0-9a-f]{32}$")
_DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_VERSION_RE = re.compile(r"^v[0-9]+\.[0-9]+\.[0-9]+$")

_SUBMIT_KEYS = frozenset(
    {"symbol", "qty", "side", "type", "time_in_force", "limit_price", "client_order_id",
     "extended_hours"}
)


class CliError(Exception):
    """The CLI exited non-zero. Carries only status numbers, never raw output."""

    def __init__(self, command: tuple[str, ...], exit_code: int,
                 http_status: Optional[int] = None, api_code: Optional[int] = None):
        self.command = command
        self.exit_code = exit_code
        self.http_status = http_status
        self.api_code = api_code
        super().__init__(
            f"alpaca {' '.join(command)} failed: exit={exit_code} "
            f"http_status={http_status} api_code={api_code}"
        )


class CliAuthError(CliError):
    """Exit code 2: the CLI could not authenticate."""


class CliMalformedOutput(Exception):
    """The CLI exited 0 but stdout was not the JSON shape expected."""


class CliRefused(Exception):
    """This module refused to run the CLI. Nothing was sent to the broker."""


@dataclass(frozen=True)
class PaperCredentials:
    """Paper API key pair. Never printed: repr and str are redacted."""

    api_key: str = field(repr=False)
    secret_key: str = field(repr=False)

    def __post_init__(self):
        if not self.api_key or not self.secret_key:
            raise CliRefused("PAPER_CREDENTIALS_MISSING")

    def __repr__(self) -> str:  # pragma: no cover - trivial
        return "PaperCredentials([REDACTED])"

    __str__ = __repr__

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "PaperCredentials":
        """Read ALPACA_PAPER_API_KEY / ALPACA_PAPER_SECRET_KEY.

        Separate names from the CLI's own ALPACA_API_KEY so a live key in the
        shell can't be picked up by accident.
        """
        return cls(env.get("ALPACA_PAPER_API_KEY", ""), env.get("ALPACA_PAPER_SECRET_KEY", ""))


@dataclass(frozen=True)
class CompletedRun:
    returncode: int
    stdout: str
    stderr: str


Runner = Callable[..., CompletedRun]


def _subprocess_runner(argv: Sequence[str], *, env: Mapping[str, str], cwd: str,
                       timeout: float) -> CompletedRun:
    try:
        proc = subprocess.run(
            list(argv), env=dict(env), cwd=cwd, timeout=timeout, shell=False,
            capture_output=True, text=True, stdin=subprocess.DEVNULL, check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise BrokerTimeout("alpaca CLI timed out") from exc
    return CompletedRun(proc.returncode, proc.stdout, proc.stderr)


def _check_decimal(name: str, value) -> str:
    text = str(value)
    if not _DECIMAL_RE.match(text):
        raise CliRefused(f"INVALID_{name.upper()}")
    try:
        if Decimal(text) <= 0:
            raise CliRefused(f"INVALID_{name.upper()}")
    except InvalidOperation as exc:
        raise CliRefused(f"INVALID_{name.upper()}") from exc
    return text


def submit_argv(payload: dict) -> list[str]:
    """Turn an order payload into CLI arguments, refusing anything outside policy."""
    if not isinstance(payload, dict) or set(payload) != _SUBMIT_KEYS:
        raise CliRefused("UNEXPECTED_ORDER_FIELDS")
    if payload["type"] != "limit":
        raise CliRefused("ONLY_LIMIT_ORDERS")
    if payload["time_in_force"] != "day":
        raise CliRefused("ONLY_DAY_TIME_IN_FORCE")
    if payload["extended_hours"] is not False:
        raise CliRefused("EXTENDED_HOURS_DISABLED")
    if payload["side"] not in ("buy", "sell"):
        raise CliRefused("INVALID_SIDE")
    symbol = payload["symbol"]
    if not isinstance(symbol, str) or not _SYMBOL_RE.match(symbol):
        raise CliRefused("INVALID_SYMBOL")
    cid = payload["client_order_id"]
    if not isinstance(cid, str) or not _CID_RE.match(cid):
        raise CliRefused("INVALID_CLIENT_ORDER_ID")
    qty = _check_decimal("qty", payload["qty"])
    limit_price = _check_decimal("limit_price", payload["limit_price"])
    # extended_hours is left off: false is the CLI default and the payload is checked above.
    return [
        "order", "submit",
        f"--symbol={symbol}",
        f"--side={payload['side']}",
        f"--qty={qty}",
        "--type=limit",
        f"--limit-price={limit_price}",
        "--time-in-force=day",
        f"--client-order-id={cid}",
    ]


class AlpacaCliTransport:
    """Implements broker.Transport (and a few read-only reads) via the Alpaca CLI."""

    def __init__(
        self,
        config: StartupConfig,
        credentials: PaperCredentials,
        binary: str | os.PathLike,
        *,
        pinned_version: str = PINNED_CLI_VERSION,
        http_timeout_s: int = 10,
        process_timeout_s: float = 60.0,
        runner: Runner = _subprocess_runner,
        config_dir: Optional[str | os.PathLike] = None,
    ):
        if config.mode is not TradingMode.PAPER:
            raise PermissionError("AlpacaCliTransport only runs in paper mode")
        if not isinstance(credentials, PaperCredentials):
            raise CliRefused("PAPER_CREDENTIALS_REQUIRED")
        path = Path(binary)
        if not path.is_absolute():
            raise CliRefused("CLI_PATH_MUST_BE_ABSOLUTE")
        if not _VERSION_RE.match(pinned_version):
            raise CliRefused("INVALID_PINNED_VERSION")
        self._binary = str(path)
        self._creds = credentials
        self._http_timeout_s = int(http_timeout_s)
        self._process_timeout_s = float(process_timeout_s)
        self._runner = runner
        if config_dir is None:
            # Empty, private directory: no saved profiles or OAuth tokens.
            self._tmp = tempfile.TemporaryDirectory(prefix="alpaca-cli-")
            config_dir = self._tmp.name
        cfg = Path(config_dir)
        if any(cfg.iterdir()):
            raise CliRefused("CLI_CONFIG_DIR_NOT_EMPTY")
        self._config_dir = str(cfg)
        self._check_version(pinned_version)

    def __repr__(self) -> str:  # pragma: no cover - trivial
        return f"AlpacaCliTransport(binary={self._binary!r}, credentials=[REDACTED])"

    # -- broker.Transport ---------------------------------------------------

    def submit_order(self, payload: dict) -> dict:
        args = submit_argv(payload)
        order = self._run_json(args, api=True)
        if not isinstance(order, dict):
            raise CliMalformedOutput("order submit did not return an object")
        return order

    def get_order_by_client_order_id(self, client_order_id: str) -> Optional[dict]:
        if not isinstance(client_order_id, str) or not _CID_RE.match(client_order_id):
            raise CliRefused("INVALID_CLIENT_ORDER_ID")
        try:
            order = self._run_json(
                ["order", "get-by-client-id", f"--client-order-id={client_order_id}"], api=True)
        except CliError as exc:
            if exc.http_status == 404:
                return None
            raise
        if not isinstance(order, dict):
            raise CliMalformedOutput("order get-by-client-id did not return an object")
        return order

    # -- read-only reads (for snapshot builders, a later slice) ------------

    def get_account(self) -> dict:
        account = self._run_json(["account", "get"], api=True)
        if not isinstance(account, dict):
            raise CliMalformedOutput("account get did not return an object")
        account.pop("account_number", None)  # CLAUDE.md §2.5
        return account

    def get_clock(self) -> dict:
        clock = self._run_json(["clock"], api=True)
        if not isinstance(clock, dict):
            raise CliMalformedOutput("clock did not return an object")
        return clock

    def get_asset(self, symbol: str) -> dict:
        if not isinstance(symbol, str) or not _SYMBOL_RE.match(symbol):
            raise CliRefused("INVALID_SYMBOL")
        asset = self._run_json(["asset", "get", f"--symbol-or-asset-id={symbol}"], api=True)
        if not isinstance(asset, dict):
            raise CliMalformedOutput("asset get did not return an object")
        return asset

    def list_positions(self) -> list:
        positions = self._run_json(["position", "list"], api=True)
        if not isinstance(positions, list):
            raise CliMalformedOutput("position list did not return a list")
        return positions

    def list_open_orders(self) -> list:
        orders = self._run_json(["order", "list", "--status=open", "--limit=500"], api=True)
        if not isinstance(orders, list):
            raise CliMalformedOutput("order list did not return a list")
        return orders

    def list_recent_orders(self) -> list:
        """Newest orders in any state. Same allowed command as list_open_orders."""
        orders = self._run_json(
            ["order", "list", "--status=all", f"--limit={RECENT_ORDER_LIMIT}"], api=True)
        if not isinstance(orders, list):
            raise CliMalformedOutput("order list did not return a list")
        return orders

    def get_latest_quote(self, symbol: str) -> dict:
        if not isinstance(symbol, str) or not _SYMBOL_RE.fullmatch(symbol):
            raise CliRefused("INVALID_SYMBOL")
        reply = self._run_json(
            ["data", "latest-quote", f"--symbol={symbol}", f"--feed={DATA_FEED}"], api=True)
        if (not isinstance(reply, dict) or reply.get("symbol") != symbol
                or not isinstance(reply.get("quote"), dict)):
            raise CliMalformedOutput("latest-quote did not return a quote for the symbol")
        return reply["quote"]

    def get_bars(self, symbol: str, timeframe: str, start: str) -> list:
        """Split-adjusted bars, oldest first, from ``start`` (YYYY-MM-DD) to now."""
        if not isinstance(symbol, str) or not _SYMBOL_RE.fullmatch(symbol):
            raise CliRefused("INVALID_SYMBOL")
        if timeframe not in BAR_TIMEFRAMES:
            raise CliRefused("INVALID_TIMEFRAME")
        if not isinstance(start, str) or not _DATE_RE.fullmatch(start):
            raise CliRefused("INVALID_START_DATE")
        reply = self._run_json(
            ["data", "bars", f"--symbol={symbol}", f"--timeframe={timeframe}", f"--start={start}",
             f"--feed={DATA_FEED}", "--adjustment=split", "--sort=asc", f"--limit={BAR_LIMIT}"],
            api=True)
        if not isinstance(reply, dict) or reply.get("symbol") != symbol:
            raise CliMalformedOutput("bars did not return the symbol")
        bars = reply.get("bars")
        if bars is None:
            bars = []
        if not isinstance(bars, list) or not all(isinstance(b, dict) for b in bars):
            raise CliMalformedOutput("bars did not return a list")
        if reply.get("next_page_token"):  # never pass off a partial history as complete
            raise CliMalformedOutput("bars were cut off")
        return bars

    # -- internals -----------------------------------------------------------

    def _env(self) -> dict[str, str]:
        env = {
            "ALPACA_API_KEY": self._creds.api_key,
            "ALPACA_SECRET_KEY": self._creds.secret_key,
            "ALPACA_LIVE_TRADE": "false",
            "ALPACA_CONFIG_DIR": self._config_dir,
            "ALPACA_OUTPUT": "json",
            "ALPACA_QUIET": "1",
            "HOME": self._config_dir,
            "PATH": "/usr/bin:/bin",
        }
        if os.name == "nt" and os.environ.get("SYSTEMROOT"):
            env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
        return env

    def _command_of(self, args: Sequence[str]) -> tuple[str, ...]:
        words = tuple(a for a in args if not a.startswith("-"))
        for n in (2, 1):
            if words[:n] in ALLOWED_COMMANDS and len(words) == n:
                return words[:n]
        raise CliRefused("COMMAND_NOT_ALLOWED")

    def _run(self, args: Sequence[str], *, api: bool) -> CompletedRun:
        command = self._command_of(args)
        argv = [self._binary, *args]
        if api:
            argv.append(f"--timeout={self._http_timeout_s}")
        result = self._runner(argv, env=self._env(), cwd=self._config_dir,
                              timeout=self._process_timeout_s)
        if result.returncode != 0:
            status, code = _error_fields(result.stderr)
            cls = CliAuthError if result.returncode == 2 else CliError
            raise cls(command, result.returncode, status, code)
        return result

    def _run_json(self, args: Sequence[str], *, api: bool):
        result = self._run(args, api=api)
        try:
            return json.loads(result.stdout, parse_float=Decimal)
        except (json.JSONDecodeError, ValueError) as exc:
            raise CliMalformedOutput("CLI stdout was not JSON") from exc

    def _check_version(self, pinned: str) -> None:
        result = self._run(["version"], api=False)
        reported = result.stdout.strip()
        if reported != pinned:
            raise CliRefused(f"CLI_VERSION_MISMATCH: expected {pinned}")


def _error_fields(stderr: str) -> tuple[Optional[int], Optional[int]]:
    try:
        err = json.loads(stderr)
    except (json.JSONDecodeError, ValueError, TypeError):
        return None, None
    if not isinstance(err, dict):
        return None, None
    status = err.get("status")
    code = err.get("code")
    return (status if isinstance(status, int) else None,
            code if isinstance(code, int) else None)
