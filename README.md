# Alpaca Investor (paper-only skeleton)

The safety rules live in `CLAUDE.md`. This skeleton enforces the first slice of them, tests first.
It has **no live trading path** and **no real broker connection** yet.

## What's here

| Module | What it does | CLAUDE.md |
|---|---|---|
| `config.py` | Startup mode gate. Unset or `paper` runs; `live` or anything else is refused with reasons. Refuses a non-paper broker URL and any attempt to turn on securities lending. | §2.1–2.2, §5, §10 |
| `models.py` | Frozen value types. Money is `Decimal`; `None` means unknown and fails every check. | §7 |
| `risk.py` | `evaluate_order()`: a pure, deny-by-default function that reports every failed check. | §2.7, §3, §6 |
| `broker.py` | `PaperBrokerAdapter`: deterministic client order IDs, record-before-send, no retries, timeout becomes `UNKNOWN`, reconcile by client order ID. | §2.8–2.9, §6 |
| `ledger.py` | Persistent list of every client order ID ever attempted. | §2.8 |
| `halt.py` | Persistent halt / kill switch. Survives restart; only a named human can clear it. | §6, §11 |
| `cli_transport.py` | `AlpacaCliTransport`: paper-only `Transport` that drives the official [Alpaca CLI](https://github.com/alpacahq/cli) through a closed command allowlist. See below. | §2, §3, §6, §10 |
| `paper_setup.py` | Loads paper keys from a locked-down env file, builds the CLI transport, and runs a read-only connection check. | §2.5, §5 |
| `audit.py` | Append-only UTC JSONL log with secret redaction. | §12 |

## Run the tests

```bash
python -m pip install pytest
python -m pytest
```

Python 3.11+, no runtime dependencies.

## Risk checks (all reported together)

Kill switch, halt, missing limits or policy version, non-Decimal money, missing or duplicate
client order ID, account not verified cash, margin or shorting not confirmed off, account not
active / not reconciled / stale, unknown or insufficient settled cash (net of open buys), expired
proposal, non-limit order, non-DAY time in force, extended hours, bad qty or price, market closed,
symbol untradable or halted, fractional qty on non-fractionable symbol, quote missing / malformed /
stale / future-dated / wrong symbol, limit too far from the quote, order below minimum, per-order
cap, per-position cap (including open buys), total exposure cap, open orders unknown or inconsistent, daily order count, daily loss limit, sell beyond held
quantity net of open sells (no shorting).

## Broker adapter behaviour

- Sends only the exact proposal the risk decision checked, and only before it expires.
- Timeout or any transport error: `UNKNOWN`, halt, never resend.
- Rejected, partially filled, unrecognised status, malformed body, wrong client order ID, or a
  broker order that doesn't match what was sent: halt.
- Reconcile looks the order up by client order ID. Resolving an unknown order does **not**
  lift the halt; a human does.

## Alpaca CLI transport

The Alpaca CLI is built for agents and runs every command immediately, with no prompts. It can
also close all positions, cancel all orders, request short locates, trade options and switch to
live. `AlpacaCliTransport` locks it down:

- Only these commands can run: `version`, `account get`, `clock`, `asset get`, `position list`,
  `order list`, `order submit`, `order get-by-client-id`, and read-only market data from the IEX
  feed: `data latest-quote`, `data bars`. There is no generic command method.
- `order submit` takes only a DAY limit order, regular hours, buy/sell, positive decimal qty and
  limit price, and this app's own client order ID. Anything else is refused before the CLI starts.
- The subprocess gets a fresh environment: paper keys, `ALPACA_LIVE_TRADE=false`, and an empty
  private config dir, so no saved profile or OAuth token is used. The parent env is never passed, except `SYSTEMROOT` on Windows (needed for DNS).
- Absolute binary path only, and the binary must report the pinned version (`v0.0.16`).
- Timeout or any CLI error on submit becomes `UNKNOWN` + halt through `PaperBrokerAdapter`.
- `account_number` is dropped from account reads.

Setup (one time):

```bash
python -m pip install -e .
scripts/install_alpaca_cli.sh            # installs the pinned CLI with Go (or: brew install alpacahq/tap/cli)
cp .env.example .env                     # .env is git-ignored
# paste your PAPER key and secret into .env
python -m alpaca_investor.paper_setup --env-file .env
```

The last command is read-only: it shows account status, cash, multiplier, shorting and whether
the market is open, and says "No orders were placed." It prints no keys or account number. The
env file may only contain `ALPACA_PAPER_API_KEY`, `ALPACA_PAPER_SECRET_KEY` and `ALPACA_CLI_BIN`;
anything else (like `TRADING_MODE` or `ALPACA_LIVE_TRADE`) is refused.

In code, `paper_setup.build_paper_transport(env)` is the one place config becomes a transport.

Known caveat: the CLI retries HTTP 429/5xx itself, including `POST /v2/orders`, with no off
switch. The retried request carries the same client order ID, so the broker should refuse a
duplicate (`VERIFY_WITH_ALPACA_CURRENT_DOCS`), and the app still treats the outcome as `UNKNOWN`.

`tests/test_cli_binary.py` checks the real binary (version pin, `--dry-run` request body,
paper routing) with fake keys when `ALPACA_CLI_BIN` is set. It sends no orders.

## Dashboard

```bash
cd web && npm install && cd ..     # first time only
python scripts/run_dashboard.py    # then open http://127.0.0.1:5173
```

Reachable only from this computer. It refuses to start, and says why, if the mode gate says no.

- `src/alpaca_investor/dashboard/`: local service that reads `.env` and runs the allowed CLI
  commands. The browser gets only an explicit list of fields, never keys or account IDs.
- `web/`: the Vite page. It can't read `.env` or any file outside `web/`.
- `runtime/`: halt state and other local records, ignored by git.

Built so far: Overview (equity, cash, buying power, day P&L, market clock, halt banner),
Positions and Orders (both refresh every 5 seconds). Read-only.

## Paper bot (practice mode)

```bash
python scripts/run_bot.py          # once each trading day at 10:00 AM New York time
python scripts/run_bot.py --once   # decide right now, then exit
```

It applies a fixed rule (`bot/strategy.py`) to SPY, QQQ, AAPL and MSFT, runs the risk engine, and
records the result in `runtime/bot-practice.jsonl` and on the dashboard's Bot page. It gets only
the broker's read methods, so practice mode cannot send an order. Settings are in `bot/settings.py`.

- Buys only when it holds none of a symbol, in whole shares up to $1,000.
- The account must contain only the bot's own trades; anything else blocks every order.
- Because nothing is bought, practice mode repeats a buy decision each day the rule still says buy.

### Sending paper orders (switched off)

`bot/trader.py` sends orders through `PaperBrokerAdapter`. It needs both `orders_enabled=True` in
`bot/settings.py` and `python scripts/run_bot.py --send-orders`.

- Every check runs twice, the second time on fresh data right before sending.
- Unfinished orders are looked up every 5 minutes and before each run. Nothing is ever resent.
- A timeout, rejection, partial fill or account mismatch halts trading until a person clears it.
- `python scripts/halt.py stop` blocks new orders at once; `status` and `clear` also exist. It does
  not cancel orders already at Alpaca.
- Everything is recorded in `runtime/audit.jsonl`.
- The bot stops once the account has 100 orders, because it can no longer check the full history.

## Not done yet (next slices)

- Run the CLI transport against a real paper account once paper keys are set up.
- Broker calendar/clock, asset and account readers to build the snapshots.
- Proposal store with nonce-bound phone approvals and expiry.
- Kill-switch cancel of open orders, session start reconciliation, daily report.
- AI research module (schema validation, budgets) — kept in a separate service with no broker access.
- `docs/broker/current-terms-checklist.md` (human-maintained).

Every broker-specific value is marked `VERIFY_WITH_ALPACA_CURRENT_DOCS` in the code.
