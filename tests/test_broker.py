"""CLAUDE.md §2.8, §2.9, §6, §11, §12, §13: idempotent submission and unknown-state handling."""
import json
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import pytest

from alpaca_investor.audit import AuditLog
from alpaca_investor.broker import (
    BrokerTimeout,
    PaperBrokerAdapter,
    SubmissionState,
    client_order_id_for,
)
from alpaca_investor.config import StartupConfig, TradingMode, resolve_startup_config
from alpaca_investor.halt import HaltSwitch
from alpaca_investor.ledger import OrderLedger
from alpaca_investor.models import Side
from alpaca_investor.risk import evaluate_order


class FakeTransport:
    """Stands in for the documented Alpaca REST API. Holds no credentials."""

    def __init__(self):
        self.submitted: list[dict] = []
        self.lookups: list[str] = []
        self.submit_behaviour = "accept"
        self.broker_orders: dict[str, dict] = {}
        self.lookup_behaviour = "normal"

    def _order(self, payload, status, filled_qty="0"):
        return {
            "id": f"broker-{len(self.submitted)}",
            "client_order_id": payload["client_order_id"],
            "symbol": payload["symbol"],
            "side": payload["side"],
            "qty": payload["qty"],
            "type": payload["type"],
            "limit_price": payload["limit_price"],
            "time_in_force": payload["time_in_force"],
            "extended_hours": payload["extended_hours"],
            "status": status,
            "filled_qty": filled_qty,
        }

    def submit_order(self, payload):
        self.submitted.append(dict(payload))
        b = self.submit_behaviour
        if b == "timeout":
            # The order *did* reach the broker; we just never heard back.
            self.broker_orders[payload["client_order_id"]] = self._order(payload, "new")
            raise BrokerTimeout("read timed out")
        if b == "timeout_lost":
            raise BrokerTimeout("connect timed out")
        if b == "explode":
            raise RuntimeError("socket closed")
        if b == "malformed":
            return {"unexpected": True}
        if b == "wrong_cid":
            o = self._order(payload, "new")
            o["client_order_id"] = "someone-else"
            return o
        status = {"accept": "new", "reject": "rejected", "partial": "partially_filled",
                  "fill": "filled", "weird": "teleported"}[b]
        filled = {"partial": "0.1", "fill": payload["qty"]}.get(b, "0")
        o = self._order(payload, status, filled)
        self.broker_orders[payload["client_order_id"]] = o
        return o

    def get_order_by_client_order_id(self, cid):
        self.lookups.append(cid)
        if self.lookup_behaviour == "timeout":
            raise BrokerTimeout("lookup timed out")
        return self.broker_orders.get(cid)


@pytest.fixture
def paper_config():
    return resolve_startup_config({"TRADING_MODE": "paper"})


@pytest.fixture
def env(tmp_path, paper_config, now):
    transport = FakeTransport()
    audit = AuditLog(tmp_path / "audit.jsonl")
    halt = HaltSwitch(tmp_path / "halt.json")
    ledger = OrderLedger(tmp_path / "ledger.json")
    adapter = PaperBrokerAdapter(paper_config, transport, ledger, halt, audit, clock=lambda: now)
    return dict(transport=transport, audit=audit, halt=halt, ledger=ledger, adapter=adapter,
                tmp=tmp_path, config=paper_config)


@pytest.fixture
def approved(proposal, account, market, portfolio, limits, system, now):
    cid = client_order_id_for(proposal.proposal_id)
    d = evaluate_order(proposal=proposal, client_order_id=cid, account=account, market=market,
                       portfolio=portfolio, limits=limits, system=system, now=now)
    assert d.approved, d.reasons
    return d


def audit_events(path):
    return [json.loads(line)["event"] for line in path.read_text().splitlines()]


# --- client order ids -------------------------------------------------------


def test_client_order_id_is_deterministic_and_unique():
    a1 = client_order_id_for("prop-1")
    assert a1 == client_order_id_for("prop-1")
    assert a1 != client_order_id_for("prop-2")
    assert len(a1) <= 48
    assert "prop-1" not in a1  # opaque, leaks nothing about the proposal


def test_client_order_id_requires_proposal_id():
    with pytest.raises(ValueError):
        client_order_id_for("")


# --- mode gate at the adapter --------------------------------------------------


def test_adapter_refuses_non_paper_config(env):
    live = StartupConfig(mode=TradingMode.LIVE, broker_base_url="https://api.alpaca.markets",
                         securities_lending_enabled=False)
    with pytest.raises(PermissionError):
        PaperBrokerAdapter(live, env["transport"], env["ledger"], env["halt"], env["audit"])


# --- happy path ----------------------------------------------------------------


def test_submit_sends_limit_day_order_with_client_id(env, proposal, approved):
    r = env["adapter"].submit(proposal, approved)
    assert r.state is SubmissionState.ACCEPTED
    [payload] = env["transport"].submitted
    assert payload == {
        "symbol": "AAPL",
        "qty": "0.5",
        "side": "buy",
        "type": "limit",
        "time_in_force": "day",
        "limit_price": "100.00",
        "client_order_id": approved.client_order_id,
        "extended_hours": False,
    }
    assert audit_events(env["tmp"] / "audit.jsonl") == ["submit_intent", "submit_result"]
    assert env["halt"].active is False


def test_risk_decision_is_persisted_in_audit(env, proposal, approved):
    env["adapter"].submit(proposal, approved)
    first = json.loads((env["tmp"] / "audit.jsonl").read_text().splitlines()[0])
    assert first["data"]["risk_decision"]["policy_version"] == "risk-v0.1.0"
    assert first["data"]["risk_decision"]["approved"] is True
    assert first["ts"].endswith("Z") or first["ts"].endswith("+00:00")


# --- refusals before anything is sent ----------------------------------------------


def test_denied_decision_is_not_sent(env, proposal, approved):
    denied = replace(approved, approved=False, reasons=("MARKET_NOT_OPEN",))
    r = env["adapter"].submit(proposal, denied)
    assert r.state is SubmissionState.NOT_SUBMITTED
    assert env["transport"].submitted == []


def test_decision_for_other_proposal_is_not_sent(env, proposal, approved):
    other = replace(proposal, proposal_id="prop-9999")
    r = env["adapter"].submit(other, approved)
    assert r.state is SubmissionState.NOT_SUBMITTED
    assert "DECISION_PROPOSAL_MISMATCH" in r.reasons
    assert env["transport"].submitted == []


def test_decision_with_foreign_client_id_is_not_sent(env, proposal, approved):
    forged = replace(approved, client_order_id="aiv1-forged")
    r = env["adapter"].submit(proposal, forged)
    assert "CLIENT_ORDER_ID_MISMATCH" in r.reasons
    assert env["transport"].submitted == []


def test_halted_adapter_sends_nothing(env, proposal, approved):
    env["halt"].trip("TEST")
    r = env["adapter"].submit(proposal, approved)
    assert r.state is SubmissionState.NOT_SUBMITTED
    assert "TRADING_HALTED" in r.reasons
    assert env["transport"].submitted == []


# --- idempotency ------------------------------------------------------------------


def test_second_submit_of_same_proposal_is_not_sent(env, proposal, approved):
    env["adapter"].submit(proposal, approved)
    r2 = env["adapter"].submit(proposal, approved)
    assert "DUPLICATE_CLIENT_ORDER_ID" in r2.reasons
    assert len(env["transport"].submitted) == 1


def test_idempotency_survives_restart(env, proposal, approved, paper_config):
    env["adapter"].submit(proposal, approved)
    restarted = PaperBrokerAdapter(
        paper_config, env["transport"], OrderLedger(env["tmp"] / "ledger.json"),
        HaltSwitch(env["tmp"] / "halt.json"), env["audit"],
        clock=lambda: proposal.expires_at - timedelta(minutes=1),
    )
    r2 = restarted.submit(proposal, approved)
    assert "DUPLICATE_CLIENT_ORDER_ID" in r2.reasons
    assert len(env["transport"].submitted) == 1


# --- unknown submission state ---------------------------------------------------------


@pytest.mark.parametrize("behaviour", ["timeout", "timeout_lost", "explode"])
def test_transport_failure_is_unknown_state_and_halts(env, proposal, approved, behaviour):
    env["transport"].submit_behaviour = behaviour
    r = env["adapter"].submit(proposal, approved)
    assert r.state is SubmissionState.UNKNOWN
    assert env["halt"].active
    assert env["halt"].reason == "UNKNOWN_SUBMISSION_STATE"
    assert len(env["transport"].submitted) == 1  # never blindly retried


def test_unknown_state_is_not_retried_by_resubmitting(env, proposal, approved):
    env["transport"].submit_behaviour = "timeout"
    env["adapter"].submit(proposal, approved)
    env["halt"].clear(operator="colten", note="test")  # even after a human clears the halt
    r2 = env["adapter"].submit(proposal, approved)
    assert "DUPLICATE_CLIENT_ORDER_ID" in r2.reasons
    assert len(env["transport"].submitted) == 1


def test_reconcile_resolves_unknown_by_client_id(env, proposal, approved):
    env["transport"].submit_behaviour = "timeout"
    env["adapter"].submit(proposal, approved)
    r = env["adapter"].reconcile(approved.client_order_id)
    assert env["transport"].lookups == [approved.client_order_id]
    assert r.state is SubmissionState.ACCEPTED
    assert r.broker_order_id
    # resolving state does not lift the halt; a human must
    assert env["halt"].active


def test_reconcile_not_found_stays_unknown(env, proposal, approved):
    env["transport"].submit_behaviour = "timeout_lost"
    env["adapter"].submit(proposal, approved)
    r = env["adapter"].reconcile(approved.client_order_id)
    assert r.state is SubmissionState.UNKNOWN
    assert "NOT_FOUND_AT_BROKER" in r.reasons
    assert len(env["transport"].submitted) == 1


def test_reconcile_lookup_timeout_stays_unknown(env, proposal, approved):
    env["transport"].submit_behaviour = "timeout"
    env["adapter"].submit(proposal, approved)
    env["transport"].lookup_behaviour = "timeout"
    r = env["adapter"].reconcile(approved.client_order_id)
    assert r.state is SubmissionState.UNKNOWN
    assert env["halt"].active


def test_reconcile_unknown_client_id_refuses(env):
    r = env["adapter"].reconcile("aiv1-never-seen")
    assert r.state is SubmissionState.UNKNOWN
    assert "NOT_IN_LEDGER" in r.reasons


# --- broker responses that halt -------------------------------------------------------


def test_rejected_order_halts(env, proposal, approved):
    env["transport"].submit_behaviour = "reject"
    r = env["adapter"].submit(proposal, approved)
    assert r.state is SubmissionState.REJECTED
    assert env["halt"].active
    assert env["halt"].reason == "BROKER_REJECTED"


def test_partial_fill_halts(env, proposal, approved):
    env["transport"].submit_behaviour = "partial"
    r = env["adapter"].submit(proposal, approved)
    assert r.state is SubmissionState.PARTIALLY_FILLED
    assert env["halt"].active


def test_full_fill_is_recorded(env, proposal, approved):
    env["transport"].submit_behaviour = "fill"
    r = env["adapter"].submit(proposal, approved)
    assert r.state is SubmissionState.FILLED
    assert env["ledger"].get(approved.client_order_id)["state"] == "FILLED"


@pytest.mark.parametrize("behaviour,code", [
    ("malformed", "MALFORMED_BROKER_RESPONSE"),
    ("wrong_cid", "BROKER_CLIENT_ORDER_ID_MISMATCH"),
    ("weird", "UNRECOGNISED_BROKER_STATUS"),
])
def test_bad_broker_response_is_unknown_and_halts(env, proposal, approved, behaviour, code):
    env["transport"].submit_behaviour = behaviour
    r = env["adapter"].submit(proposal, approved)
    assert r.state is SubmissionState.UNKNOWN
    assert code in r.reasons
    assert env["halt"].active


def test_reconcile_detects_broker_state_mismatch(env, proposal, approved):
    env["adapter"].submit(proposal, approved)
    env["transport"].broker_orders[approved.client_order_id]["qty"] = "5"
    r = env["adapter"].reconcile(approved.client_order_id)
    assert "BROKER_STATE_MISMATCH" in r.reasons
    assert env["halt"].active


def test_reconcile_detects_vanished_order(env, proposal, approved):
    env["adapter"].submit(proposal, approved)
    env["transport"].broker_orders.clear()
    r = env["adapter"].reconcile(approved.client_order_id)
    assert "BROKER_STATE_MISMATCH" in r.reasons
    assert env["halt"].active


# --- halt / kill switch persistence ------------------------------------------------------


def test_halt_survives_restart(tmp_path):
    HaltSwitch(tmp_path / "h.json").trip("KILL_SWITCH")
    again = HaltSwitch(tmp_path / "h.json")
    assert again.active and again.reason == "KILL_SWITCH"


def test_halt_clear_needs_named_operator(tmp_path):
    h = HaltSwitch(tmp_path / "h.json")
    h.trip("KILL_SWITCH")
    with pytest.raises(ValueError):
        h.clear(operator="", note="")
    h.clear(operator="colten", note="reviewed")
    assert HaltSwitch(tmp_path / "h.json").active is False


def test_corrupt_halt_file_fails_closed(tmp_path):
    (tmp_path / "h.json").write_text("{not json")
    assert HaltSwitch(tmp_path / "h.json").active


def test_corrupt_ledger_refuses_to_load(tmp_path):
    (tmp_path / "l.json").write_text("{not json")
    with pytest.raises(RuntimeError):
        OrderLedger(tmp_path / "l.json")


# --- secrets never reach the audit log -----------------------------------------------


def test_audit_redacts_secret_like_keys(tmp_path):
    log = AuditLog(tmp_path / "a.jsonl")
    log.append("x", {"api_key": "PK123", "nested": {"secret": "s3", "Authorization": "Bearer t"},
                     "account_number": "123456789", "symbol": "AAPL"})
    text = (tmp_path / "a.jsonl").read_text()
    for leaked in ("PK123", "s3", "Bearer t", "123456789"):
        assert leaked not in text
    assert "AAPL" in text


def test_adapter_never_holds_credentials(env):
    attrs = " ".join(vars(env["adapter"]).keys()).lower()
    for word in ("secret", "key", "token", "password"):
        assert word not in attrs


# --- approval covers one exact, unexpired order ------------------------------


@pytest.mark.parametrize("change", [
    {"qty": Decimal("50")},
    {"limit_price": Decimal("100.50")},
    {"symbol": "MSFT"},
    {"side": Side.SELL},
])
def test_changed_proposal_is_refused(env, proposal, approved, change):
    r = env["adapter"].submit(replace(proposal, **change), approved)
    assert r.state is SubmissionState.NOT_SUBMITTED
    assert "PROPOSAL_CHANGED_SINCE_DECISION" in r.reasons
    assert env["transport"].submitted == []


def test_proposal_that_expired_after_the_decision_is_refused(env, proposal, approved):
    late = PaperBrokerAdapter(env["config"], env["transport"], env["ledger"], env["halt"],
                              env["audit"], clock=lambda: proposal.expires_at)
    r = late.submit(proposal, approved)
    assert r.state is SubmissionState.NOT_SUBMITTED
    assert r.reasons == ("PROPOSAL_EXPIRED",)
    assert env["transport"].submitted == []


@pytest.mark.parametrize("field,value", [
    ("limit_price", "999"),
    ("limit_price", None),
    ("type", "market"),
    ("time_in_force", "gtc"),
    ("extended_hours", True),
])
def test_broker_order_with_other_terms_halts(env, proposal, approved, monkeypatch, field, value):
    original = env["transport"]._order
    monkeypatch.setattr(env["transport"], "_order",
                        lambda *a, **k: {**original(*a, **k), field: value})
    r = env["adapter"].submit(proposal, approved)
    assert "BROKER_STATE_MISMATCH" in r.reasons
    assert env["halt"].active
