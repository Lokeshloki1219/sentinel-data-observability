"""
Sentinel — Append-Only Audit Log (Spec §7.13, §12).

Every state transition and action in the system is recorded as an
immutable ``AuditEntry``.  This module provides a single entry point
for creating and persisting entries.

Design rule from the spec: "Audit everything.  Append-only log of:
proposed action, decision, who/when, and outcome."
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple

from sentinel.observability.store import AUDIT_GENESIS_HASH, audit_entry_hash, to_utc
from sentinel.schemas import (
    ActorType,
    AuditEntry,
    AuditEvent,
)


def log_event(
    store,
    event: AuditEvent,
    incident_id: Optional[str] = None,
    detail: Optional[Dict[str, Any]] = None,
    actor: ActorType = ActorType.system,
) -> AuditEntry:
    """Create and persist an audit log entry.

    Parameters
    ----------
    store:
        The ``SentinelStore`` (or any object exposing
        ``save_audit_entry(entry)``).
    event:
        The audit event type (e.g. ``incident_created``,
        ``action_executed``).
    incident_id:
        The related incident ID, if any.
    detail:
        Event-specific payload — a free-form dict that captures context
        (e.g. the action target, resolution reason, outcome values).
    actor:
        Who/what triggered this event (``system`` or ``human``).

    Returns
    -------
    AuditEntry
        The newly created, persisted audit entry.
    """
    entry = AuditEntry(
        entry_id=str(uuid.uuid4()),
        ts=datetime.now(timezone.utc),
        incident_id=incident_id,
        event=event,
        actor=actor,
        detail=detail or {},
    )
    store.save_audit(entry)
    return entry


def verify_audit_chain(store) -> Tuple[bool, Optional[int]]:
    """Recompute the audit hash chain.

    Returns ``(True, None)`` when every link is intact, else ``(False, seq)``
    naming the first broken entry (edited detail, deleted or re-ordered row).
    shortcut: truncating the newest rows is not detectable without an external
    anchor of the last hash; publish/export the head hash if that matters.
    """
    prev = AUDIT_GENESIS_HASH
    for expected_seq, row in enumerate(store.get_audit_chain(), start=1):
        signed = json.loads(row["detail"])  # the hashed entry; the displayed columns must match it
        if (
            row["seq"] != expected_seq
            or row["prev_hash"] != prev
            or row["hash"] != audit_entry_hash(prev, row["detail"])
            or (row["entry_id"], row["event"], row["actor"], row["incident_id"])
            != (signed.get("entry_id"), signed.get("event"), signed.get("actor"), signed.get("incident_id"))
            or to_utc(row["ts"]) != to_utc(datetime.fromisoformat(signed["ts"]))
        ):
            return False, row["seq"]
        prev = row["hash"]
    return True, None
