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
cap, per-position cap, total exposure cap, daily order count, daily loss limit, sell beyond held
quantity (no shorting).

## Broker adapter behaviour

- Timeout or any transport error: `UNKNOWN`, halt, never resend.
- Rejected, partially filled, unrecognised status, malformed body, wrong client order ID, or a
  broker order that doesn't match what was sent: halt.
- Reconcile looks the order up by client order ID. Resolving an unknown order does **not**
  lift the halt; a human does.

## Not done yet (next slices)

- A real `Transport` for the Alpaca paper REST API (credentials stay inside it).
- Broker calendar/clock, asset and account readers to build the snapshots.
- Proposal store with nonce-bound phone approvals and expiry.
- Kill-switch cancel of open orders, session start reconciliation, daily report.
- AI research module (schema validation, budgets) — kept in a separate service with no broker access.
- `docs/broker/current-terms-checklist.md` (human-maintained).

Every broker-specific value is marked `VERIFY_WITH_ALPACA_CURRENT_DOCS` in the code.
