"""Persistent record of every client order ID we have ever tried to send.

A client order ID is written here *before* the request goes out, so a crash
or timeout can never lead to a second order for the same proposal.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Optional


class OrderLedger:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._orders: dict[str, dict] = {}
        if self.path.exists():
            try:
                self._orders = json.loads(self.path.read_text(encoding="utf-8"))
            except Exception as exc:
                raise RuntimeError("order ledger unreadable; refusing to start") from exc

    def __contains__(self, cid: str) -> bool:
        return cid in self._orders

    def get(self, cid: str) -> Optional[dict]:
        rec = self._orders.get(cid)
        return dict(rec) if rec else None

    def client_order_ids(self) -> frozenset[str]:
        return frozenset(self._orders)

    def put(self, cid: str, record: dict) -> None:
        self._orders[cid] = dict(record)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._orders, sort_keys=True, default=str))
        os.replace(tmp, self.path)
