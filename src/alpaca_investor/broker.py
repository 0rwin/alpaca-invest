"""Paper-only broker adapter (CLAUDE.md §2.8, §2.9, §6).

The adapter never sees credentials: those live inside the Transport, which
talks to the documented Alpaca REST API. The adapter accepts only a structured
OrderProposal plus a matching, approved RiskDecision. It never accepts
natural-language instructions.

Rules enforced here:
- one deterministic client order ID per proposal, recorded before sending;
- only the exact proposal the risk decision checked can be sent, and only before it expires;
- a client order ID is never sent twice, even after a restart or a timeout;
- a timeout or transport error is UNKNOWN_SUBMISSION_STATE, never a retry;
- rejections, partial fills, malformed or mismatched responses halt trading;
- the halt is lifted only by a human (see halt.py).
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from enum import Enum
from typing import Callable, Optional, Protocol

from .audit import AuditLog
from .config import StartupConfig, TradingMode
from .halt import HaltSwitch
from .ledger import OrderLedger
from .models import OrderProposal, RiskDecision

CLIENT_ORDER_ID_PREFIX = "aiv1-"


class BrokerTimeout(Exception):
    """The request may or may not have reached the broker."""


class Transport(Protocol):
    def submit_order(self, payload: dict) -> dict: ...

    def get_order_by_client_order_id(self, client_order_id: str) -> Optional[dict]: ...


class SubmissionState(Enum):
    NOT_SUBMITTED = "NOT_SUBMITTED"
    PENDING = "PENDING"  # written to the ledger, request in flight
    UNKNOWN = "UNKNOWN"
    ACCEPTED = "ACCEPTED"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    FILLED = "FILLED"
    CANCELED = "CANCELED"
    REJECTED = "REJECTED"


# VERIFY_WITH_ALPACA_CURRENT_DOCS: order status strings. Anything not listed
# here is treated as unrecognised, which halts trading.
_STATUS_MAP = {
    "new": SubmissionState.ACCEPTED,
    "accepted": SubmissionState.ACCEPTED,
    "pending_new": SubmissionState.ACCEPTED,
    "partially_filled": SubmissionState.PARTIALLY_FILLED,
    "filled": SubmissionState.FILLED,
    "canceled": SubmissionState.CANCELED,
    "expired": SubmissionState.CANCELED,
    "done_for_day": SubmissionState.CANCELED,
    "rejected": SubmissionState.REJECTED,
}


@dataclass(frozen=True)
class SubmissionResult:
    client_order_id: Optional[str]
    state: SubmissionState
    reasons: tuple[str, ...] = ()
    broker_order_id: Optional[str] = None


def client_order_id_for(proposal_id: str) -> str:
    """Deterministic, opaque ID: the same proposal can only ever map to one order.

    VERIFY_WITH_ALPACA_CURRENT_DOCS: client_order_id length limit and that the
    broker rejects a reused client_order_id.
    """
    if not proposal_id:
        raise ValueError("proposal_id is required")
    digest = hashlib.sha256(proposal_id.encode("utf-8")).hexdigest()[:32]
    return CLIENT_ORDER_ID_PREFIX + digest


def build_order_payload(proposal: OrderProposal, client_order_id: str) -> dict:
    # VERIFY_WITH_ALPACA_CURRENT_DOCS: field names for POST /v2/orders.
    return {
        "symbol": proposal.symbol,
        "qty": str(proposal.qty),
        "side": proposal.side.value,
        "type": proposal.order_type.value,
        "time_in_force": proposal.time_in_force.value,
        "limit_price": str(proposal.limit_price),
        "client_order_id": client_order_id,
        "extended_hours": False,
    }


def _dec(value) -> Optional[Decimal]:
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class PaperBrokerAdapter:
    def __init__(
        self,
        config: StartupConfig,
        transport: Transport,
        ledger: OrderLedger,
        halt: HaltSwitch,
        audit: AuditLog,
        *,
        clock: Callable[[], datetime] = _utc_now,
    ):
        if config.mode is not TradingMode.PAPER:
            raise PermissionError("PaperBrokerAdapter only runs in paper mode")
        self._config = config
        self._transport = transport
        self._ledger = ledger
        self._halt = halt
        self._audit = audit
        self._clock = clock

    # -- submission ---------------------------------------------------------

    def submit(self, proposal: OrderProposal, decision: RiskDecision) -> SubmissionResult:
        cid = client_order_id_for(proposal.proposal_id)
        refusal = self._pre_submit_refusals(proposal, decision, cid)
        if refusal:
            self._audit.append(
                "submit_refused",
                {"client_order_id": cid, "reasons": list(refusal),
                 "risk_decision": decision.to_record()},
            )
            return SubmissionResult(cid, SubmissionState.NOT_SUBMITTED, refusal)

        payload = build_order_payload(proposal, cid)
        self._ledger.put(cid, {"state": SubmissionState.PENDING.value, "payload": payload,
                               "broker_order_id": None})
        self._audit.append(
            "submit_intent",
            {"client_order_id": cid, "payload": payload, "risk_decision": decision.to_record()},
        )

        try:
            response = self._transport.submit_order(payload)
        except Exception as exc:  # timeout, connection reset, anything
            return self._unknown(cid, payload, "UNKNOWN_SUBMISSION_STATE",
                                 detail=type(exc).__name__)

        result = self._interpret(cid, payload, response)
        self._audit.append(
            "submit_result",
            {"client_order_id": cid, "state": result.state.value, "reasons": list(result.reasons),
             "broker_order_id": result.broker_order_id, "response": response},
        )
        return result

    def _pre_submit_refusals(self, proposal, decision, cid) -> tuple[str, ...]:
        r: list[str] = []
        if self._halt.active:
            r.append("TRADING_HALTED")
        if decision.approved is not True:
            r.append("RISK_DECISION_NOT_APPROVED")
        if decision.proposal_id != proposal.proposal_id:
            r.append("DECISION_PROPOSAL_MISMATCH")
        if decision.proposal != proposal:
            r.append("PROPOSAL_CHANGED_SINCE_DECISION")
        if self._clock() >= proposal.expires_at:
            r.append("PROPOSAL_EXPIRED")
        if decision.client_order_id != cid:
            r.append("CLIENT_ORDER_ID_MISMATCH")
        if not decision.policy_version:
            r.append("RISK_POLICY_VERSION_MISSING")
        if cid in self._ledger:
            r.append("DUPLICATE_CLIENT_ORDER_ID")
        return tuple(r)

    # -- reconciliation -------------------------------------------------------

    def reconcile(self, client_order_id: str) -> SubmissionResult:
        """Look up broker state by client order ID. Never resubmits."""
        record = self._ledger.get(client_order_id)
        if record is None:
            return SubmissionResult(client_order_id, SubmissionState.UNKNOWN, ("NOT_IN_LEDGER",))
        payload = record["payload"]
        previous = SubmissionState(record["state"])

        try:
            order = self._transport.get_order_by_client_order_id(client_order_id)
        except Exception as exc:
            self._halt.trip("RECONCILIATION_FAILED")
            self._audit.append("reconcile_failed",
                               {"client_order_id": client_order_id, "error": type(exc).__name__})
            return SubmissionResult(client_order_id, previous, ("RECONCILIATION_FAILED",),
                                    record.get("broker_order_id"))

        if order is None:
            if previous in (SubmissionState.UNKNOWN, SubmissionState.PENDING):
                # Could still appear later. Do not resend; a human decides.
                self._halt.trip("UNKNOWN_SUBMISSION_STATE")
                self._audit.append("reconcile_not_found", {"client_order_id": client_order_id})
                return SubmissionResult(client_order_id, SubmissionState.UNKNOWN,
                                        ("NOT_FOUND_AT_BROKER",))
            self._halt.trip("BROKER_STATE_MISMATCH")
            self._audit.append("reconcile_mismatch",
                               {"client_order_id": client_order_id, "detail": "order vanished"})
            return SubmissionResult(client_order_id, previous, ("BROKER_STATE_MISMATCH",),
                                    record.get("broker_order_id"))

        result = self._interpret(client_order_id, payload, order)
        self._audit.append(
            "reconcile_result",
            {"client_order_id": client_order_id, "previous": previous.value,
             "state": result.state.value, "reasons": list(result.reasons), "response": order},
        )
        return result

    # -- helpers ----------------------------------------------------------

    def _unknown(self, cid, payload, reason, detail=None) -> SubmissionResult:
        self._ledger.put(cid, {"state": SubmissionState.UNKNOWN.value, "payload": payload,
                               "broker_order_id": None})
        self._halt.trip("UNKNOWN_SUBMISSION_STATE")
        self._audit.append("submit_unknown",
                           {"client_order_id": cid, "reason": reason, "detail": detail})
        return SubmissionResult(cid, SubmissionState.UNKNOWN, (reason,))

    def _interpret(self, cid: str, payload: dict, order) -> SubmissionResult:
        """Turn a broker order object into a state, halting on anything off."""
        reasons: list[str] = []
        if not isinstance(order, dict) or "status" not in order or "client_order_id" not in order:
            return self._settle(cid, payload, SubmissionState.UNKNOWN, None,
                                ["MALFORMED_BROKER_RESPONSE"], halt="MALFORMED_BROKER_RESPONSE")

        broker_id = order.get("id")
        if order["client_order_id"] != cid:
            return self._settle(cid, payload, SubmissionState.UNKNOWN, broker_id,
                                ["BROKER_CLIENT_ORDER_ID_MISMATCH"],
                                halt="BROKER_CLIENT_ORDER_ID_MISMATCH")

        state = _STATUS_MAP.get(str(order["status"]))
        if state is None:
            return self._settle(cid, payload, SubmissionState.UNKNOWN, broker_id,
                                ["UNRECOGNISED_BROKER_STATUS"], halt="UNRECOGNISED_BROKER_STATUS")

        # Does the broker's order match what we asked for?
        # VERIFY_WITH_ALPACA_CURRENT_DOCS: a missing field counts as a mismatch.
        for field in ("symbol", "side", "type", "time_in_force", "extended_hours"):
            if order.get(field) != payload[field]:
                reasons.append("BROKER_STATE_MISMATCH")
        for field in ("qty", "limit_price"):
            if _dec(order.get(field)) != _dec(payload[field]):
                reasons.append("BROKER_STATE_MISMATCH")
        filled = _dec(order.get("filled_qty", "0"))
        if filled is None or filled > _dec(payload["qty"]):
            reasons.append("BROKER_STATE_MISMATCH")
        if reasons:
            return self._settle(cid, payload, state, broker_id, reasons,
                                halt="BROKER_STATE_MISMATCH")

        if state is SubmissionState.REJECTED:
            return self._settle(cid, payload, state, broker_id, ["BROKER_REJECTED"],
                                halt="BROKER_REJECTED")
        if state is SubmissionState.PARTIALLY_FILLED:
            return self._settle(cid, payload, state, broker_id, ["PARTIAL_FILL"],
                                halt="PARTIAL_FILL")
        return self._settle(cid, payload, state, broker_id, [])

    def _settle(self, cid, payload, state, broker_id, reasons, halt=None) -> SubmissionResult:
        self._ledger.put(cid, {"state": state.value, "payload": payload,
                               "broker_order_id": broker_id})
        if halt:
            self._halt.trip(halt)
        return SubmissionResult(cid, state, tuple(dict.fromkeys(reasons)), broker_id)
