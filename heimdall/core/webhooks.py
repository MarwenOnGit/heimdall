"""A log of webhook deliveries, in and out, for the console.

This is for people to look at. Nothing in it is evidence, reaches the model or
changes an incident; the audit log stays the record of what Heimdall did.
"""

import json
import logging
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

log = logging.getLogger("heimdall.webhooks")

KEEP = 500


class WebhookLog:
    def __init__(
        self, conn: sqlite3.Connection, clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    ) -> None:
        self._conn = conn
        self._clock = clock

    def record(
        self, source: str, target: str, event: str, outcome: str, detail: dict[str, Any]
    ) -> None:
        try:
            cursor = self._conn.execute(
                "INSERT INTO webhooks (at, source, target, event, outcome, detail_json)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (self._clock().isoformat(), source, target, event, outcome, json.dumps(detail)),
            )
            oldest = (cursor.lastrowid or 0) - KEEP
            self._conn.execute("DELETE FROM webhooks WHERE id <= ?", (oldest,))
        except sqlite3.Error:
            # Only for display: losing a row must never stop incident handling.
            log.warning("could not record a %s webhook", source)

    def recent(self, limit: int = 100) -> list[dict[str, Any]]:
        """The latest deliveries, newest first."""
        rows = self._conn.execute(
            "SELECT * FROM webhooks ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [
            {
                "id": r["id"],
                "at": r["at"],
                "source": r["source"],
                "target": r["target"],
                "event": r["event"],
                "outcome": r["outcome"],
                "detail": json.loads(r["detail_json"]),
            }
            for r in rows
        ]
