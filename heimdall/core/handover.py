"""What a person does with an incident Heimdall handed over: take it, close it.

Taking an incident freezes Heimdall, so nothing it does gets in that person's
way. Closing the last taken incident lifts that freeze again. A freeze an
operator set by hand is never lifted here.
"""

import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime

from heimdall.core.actions import ActionStore
from heimdall.core.audit import AuditLog, EventType
from heimdall.core.incidents import IncidentManager
from heimdall.core.models import Incident, IncidentState


class HandoverError(Exception):
    """Refused, with the reason to show the person who asked."""


def _text(value: str, what: str, limit: int) -> str:
    value = value.strip()
    if not 0 < len(value) <= limit:
        raise HandoverError(f"{what} must be 1 to {limit} characters")
    return value


class Handovers:
    def __init__(
        self,
        conn: sqlite3.Connection,
        audit: AuditLog,
        manager: IncidentManager,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._conn = conn
        self._audit = audit
        self._manager = manager
        self._actions = ActionStore(conn)
        self._clock = clock

    def owners(self) -> dict[str, dict[str, str]]:
        """Who took each incident, and when."""
        rows = self._conn.execute("SELECT incident_id, owner, taken_at FROM handovers").fetchall()
        return {r["incident_id"]: {"by": r["owner"], "at": r["taken_at"]} for r in rows}

    def _handed_over(self, incident_id: str) -> None:
        try:
            state = self._manager.get(incident_id).state
        except KeyError:
            raise HandoverError(f"no incident {incident_id}") from None
        if state is not IncidentState.ESCALATED:
            raise HandoverError(f"{incident_id} is {state}, not handed to a human")

    def take(self, incident_id: str, by: str) -> None:
        """Make `by` the owner and freeze Heimdall. One owner per incident."""
        by = _text(by, "your name", 60)
        now = self._clock().isoformat()
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            self._handed_over(incident_id)
            owner = self.owners().get(incident_id)
            if owner is not None:
                raise HandoverError(f"{owner['by']} already has this incident")
            self._conn.execute(
                "INSERT INTO handovers (incident_id, owner, taken_at) VALUES (?, ?, ?)",
                (incident_id, by, now),
            )
            self._conn.execute(
                "UPDATE incidents SET updated_at = ? WHERE id = ?", (now, incident_id)
            )
            froze = self._actions.hold()
            self._conn.execute("COMMIT")
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise
        self._audit.append(EventType.TAKEN_OVER, {"by": by}, actor="human", incident_id=incident_id)
        if froze:
            self._audit.append(
                EventType.FREEZE, {"frozen": True}, actor="human", incident_id=incident_id
            )

    def resolve(self, incident_id: str, by: str, note: str) -> Incident:
        """Close the incident with what was done about it. Anyone may: whoever
        took it may have gone home."""
        by = _text(by, "your name", 60)
        note = _text(note, "the note", 1000)
        self._handed_over(incident_id)
        incident = self._manager.transition(incident_id, IncidentState.RESOLVED, reason=note, by=by)
        if self._actions.release():
            self._audit.append(
                EventType.FREEZE, {"frozen": False}, actor="human", incident_id=incident_id
            )
        return incident
