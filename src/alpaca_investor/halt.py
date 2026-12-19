"""Persistent trading halt / kill switch (CLAUDE.md §6, §11).

Once tripped, the halt survives restarts and is lifted only by a named human
operator. An unreadable halt file counts as halted.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional


class HaltSwitch:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.active: bool = False
        self.reason: Optional[str] = None
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self.active = bool(data["active"])
            self.reason = data.get("reason")
        except Exception:
            self.active, self.reason = True, "HALT_STATE_UNREADABLE"

    def _save(self, extra: dict) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"active": self.active, "reason": self.reason, **extra}))
        os.replace(tmp, self.path)

    def trip(self, reason: str) -> None:
        if self.active:  # keep the first reason; it's the root cause
            return
        self.active, self.reason = True, reason
        self._save({"tripped_at": datetime.now(timezone.utc).isoformat()})

    def clear(self, *, operator: str, note: str) -> None:
        if not operator or not operator.strip():
            raise ValueError("clearing a halt requires a named human operator")
        self.active, self.reason = False, None
        self._save(
            {
                "cleared_by": operator,
                "note": note,
                "cleared_at": datetime.now(timezone.utc).isoformat(),
            }
        )
