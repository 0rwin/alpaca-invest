"""Order sending for the paper bot. Switched off: see ``BotSettings.orders_enabled``.

This is the only bot module that can send an order, and it does so only through
``PaperBrokerAdapter``: recorded before sending, never sent twice, halted on doubt.
The adapter is rebuilt for every use, so a halt made by another program counts.
"""
from __future__ import annotations

import time as _time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

from ..audit import AuditLog
from ..broker import PaperBrokerAdapter, SubmissionState
from ..config import StartupConfig, StartupRefused
from ..halt import HaltSwitch
from ..ledger import OrderLedger
from ..models import OrderProposal, RiskDecision
from .practice import Paths, _utc_now
from .settings import SETTINGS, BotSettings

FOLLOW_UP_EVERY = timedelta(minutes=5)
UNFINISHED = frozenset(s.value for s in (
    SubmissionState.PENDING, SubmissionState.UNKNOWN, SubmissionState.ACCEPTED,
    SubmissionState.PARTIALLY_FILLED))


def trip_halt(path: Path, reason: str, sleep: Callable[[float], None] = _time.sleep) -> bool:
    """Halt and confirm it was saved. Windows can briefly lock a file that is being read."""
    for _ in range(20):
        try:
            HaltSwitch(path).trip(reason)
        except OSError:
            pass
        saved = HaltSwitch(path)
        if saved.active and saved.reason != "HALT_STATE_UNREADABLE":
            return True
        sleep(0.05)
    return HaltSwitch(path).active


class OrderSender:
    def __init__(self, config: StartupConfig, transport, paths: Paths,
                 settings: BotSettings = SETTINGS, now: Callable[[], datetime] = _utc_now,
                 sleep: Callable[[float], None] = _time.sleep):
        if settings.orders_enabled is not True:
            raise StartupRefused(("BOT_ORDERS_SWITCHED_OFF",))
        self._config, self._transport, self._paths = config, transport, paths
        self._now, self.sleep = now, sleep
        self._audit = AuditLog(paths.audit)
        self._next_follow_up = None
        self.broken = False  # blocks sending until a restart, even if the halt can't be saved
        self._adapter()  # refuses anything but paper mode, and an unreadable ledger

    def _adapter(self) -> PaperBrokerAdapter:
        return PaperBrokerAdapter(self._config, self._transport, OrderLedger(self._paths.ledger),
                                  HaltSwitch(self._paths.halt), self._audit, clock=self._now)

    @property
    def blocked(self) -> bool:
        return self.broken or HaltSwitch(self._paths.halt).active

    def halt(self, reason: str) -> None:
        if not trip_halt(self._paths.halt, reason, self.sleep):
            self.broken = True

    def send(self, proposal: OrderProposal, decision: RiskDecision) -> dict:
        if self.broken:
            return {"state": SubmissionState.NOT_SUBMITTED.value, "reasons": ["TRADING_HALTED"]}
        try:
            result = self._adapter().submit(proposal, decision)
        except Exception:  # for example a full disk: assume the worst and stop
            self.broken = True
            self.halt("ORDER_SENDING_FAILED")
            return {"state": SubmissionState.UNKNOWN.value, "reasons": ["ORDER_SENDING_FAILED"]}
        if result.reasons and result.state is not SubmissionState.NOT_SUBMITTED:
            self.halt(result.reasons[0])
        return {"state": result.state.value, "reasons": list(result.reasons)}

    def follow_up(self, *, force: bool = False) -> None:
        """Ask the broker what became of every unfinished order. Never resends."""
        now = self._now()
        if not force and self._next_follow_up is not None and now < self._next_follow_up:
            return
        self._next_follow_up = now + FOLLOW_UP_EVERY
        try:
            for cid in unfinished(OrderLedger(self._paths.ledger)):
                result = self._adapter().reconcile(cid)
                if result.reasons:
                    self.halt(result.reasons[0])
        except Exception:
            self.broken = True
            self.halt("RECONCILIATION_FAILED")


def unfinished(ledger: OrderLedger) -> list[str]:
    return sorted(c for c in ledger.client_order_ids() if ledger.get(c)["state"] in UNFINISHED)


def review_before_clearing(ledger: OrderLedger, lookup: Callable) -> tuple[list[str], list[str]]:
    """For a person clearing a halt: (orders the broker never got, orders that block clearing)."""
    never_arrived, blocking = [], []
    for cid in unfinished(ledger):
        order = lookup(cid)
        if order is None and ledger.get(cid)["state"] in ("PENDING", "UNKNOWN"):
            never_arrived.append(cid)
        elif order is None or order.get("status") == "partially_filled":
            blocking.append(cid)
    return never_arrived, blocking


def mark_never_arrived(ledger: OrderLedger, cids: list[str]) -> None:
    """The ID stays in the ledger, so that order can still never be sent again."""
    for cid in cids:
        ledger.put(cid, {**ledger.get(cid), "state": SubmissionState.NOT_SUBMITTED.value})
