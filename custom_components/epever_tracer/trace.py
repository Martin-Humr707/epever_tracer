"""In-memory record of Modbus transactions on one gateway."""
from __future__ import annotations

import threading
from collections import deque
from datetime import datetime, timezone
from typing import Any

MAX_TRANSACTIONS = 1000   # most recent transactions of all devices
MAX_FAILURES = 50         # failures kept together with what preceded them
CONTEXT = 10              # transactions kept before each failure


class BusTrace:
    """Keeps recent transactions, failures with their context, and totals per unit ID."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._started = datetime.now(timezone.utc)
        self._recent: deque[dict[str, Any]] = deque(maxlen=MAX_TRANSACTIONS)
        self._failures: deque[dict[str, Any]] = deque(maxlen=MAX_FAILURES)
        self._units: dict[int, dict[str, Any]] = {}

    def record(
        self,
        *,
        unit: int,
        op: str,
        address: int,
        count: int,
        attempt: int,
        duration_ms: float,
        error: str | None,
    ) -> None:
        """Store one finished request. `time` is when it ended (UTC)."""
        item: dict[str, Any] = {
            "time": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "unit": unit,
            "op": op,
            "address": f"0x{address:04X}",
            "count": count,
            "attempt": attempt,
            "ms": round(duration_ms, 1),
        }
        if error is not None:
            item["error"] = error

        with self._lock:
            stats = self._units.setdefault(
                unit,
                {"requests": 0, "errors": 0, "ok_ms_sum": 0.0, "ok_ms_max": 0.0, "errors_by_request": {}},
            )
            stats["requests"] += 1
            if error is None:
                stats["ok_ms_sum"] += duration_ms
                stats["ok_ms_max"] = max(stats["ok_ms_max"], duration_ms)
            else:
                stats["errors"] += 1
                key = f"{op} 0x{address:04X}"
                stats["errors_by_request"][key] = stats["errors_by_request"].get(key, 0) + 1
                self._failures.append({"failed": item, "before": list(self._recent)[-CONTEXT:]})
            self._recent.append(item)

    def as_dict(self) -> dict[str, Any]:
        """Return a copy suitable for the diagnostics download."""
        with self._lock:
            units = {}
            for unit, s in sorted(self._units.items()):
                ok = s["requests"] - s["errors"]
                units[str(unit)] = {
                    "requests": s["requests"],
                    "errors": s["errors"],
                    "ok_ms_avg": round(s["ok_ms_sum"] / ok, 1) if ok else None,
                    "ok_ms_max": round(s["ok_ms_max"], 1),
                    "errors_by_request": dict(s["errors_by_request"]),
                }
            return {
                "since": self._started.isoformat(timespec="seconds"),
                "units": units,
                "failures": [
                    {"failed": dict(f["failed"]), "before": [dict(i) for i in f["before"]]}
                    for f in self._failures
                ],
                "recent": [dict(i) for i in self._recent],
            }
