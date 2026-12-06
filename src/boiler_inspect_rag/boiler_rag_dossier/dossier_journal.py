"""SQLite WAL persistence and atomic JSON export for inspection dossiers and epoch audits."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from boiler_inspect_rag.core import atomic_write_json

from .contracts import DossierAuditEntry, EpochSyncEvent

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS inspection_dossiers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dossier_id TEXT NOT NULL UNIQUE,
    session_id TEXT NOT NULL,
    inspector_id TEXT NOT NULL,
    as_of_date TEXT NOT NULL,
    raw_query TEXT NOT NULL,
    rewritten_query TEXT NOT NULL,
    equipment_type TEXT,
    equipment_tag TEXT,
    pressure_mpa REAL,
    effective_trades_json TEXT NOT NULL,
    acl_denied_count INTEGER NOT NULL,
    cross_trade_blocked INTEGER NOT NULL,
    epoch_revision INTEGER NOT NULL,
    config_hash TEXT NOT NULL,
    checklist_status TEXT NOT NULL,
    reason_code TEXT NOT NULL,
    step_count INTEGER NOT NULL,
    zero_revoked_citations INTEGER NOT NULL,
    zero_unauthorized_citations INTEGER NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_dossiers_created ON inspection_dossiers(id DESC);

CREATE TABLE IF NOT EXISTS dossier_epoch_sync_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    epoch_revision INTEGER NOT NULL,
    config_hash TEXT NOT NULL,
    action TEXT NOT NULL,
    detail TEXT NOT NULL,
    recorded_at TEXT NOT NULL
);
"""


def init_dossier_tables(conn: sqlite3.Connection) -> None:
    """Create dossier and epoch-sync audit tables inside an open WAL connection."""
    conn.executescript(_SCHEMA_SQL)


def insert_dossier_entry(conn: sqlite3.Connection, entry: DossierAuditEntry) -> None:
    """Insert an inspection dossier entry within an immediate SQLite transaction."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(
            """
            INSERT INTO inspection_dossiers (
                dossier_id, session_id, inspector_id, as_of_date,
                raw_query, rewritten_query, equipment_type, equipment_tag, pressure_mpa,
                effective_trades_json, acl_denied_count, cross_trade_blocked,
                epoch_revision, config_hash, checklist_status, reason_code,
                step_count, zero_revoked_citations, zero_unauthorized_citations,
                payload_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                entry.dossier_id,
                entry.session_id,
                entry.inspector_id,
                entry.as_of_date,
                entry.raw_query,
                entry.rewritten_query,
                entry.equipment_type,
                entry.equipment_tag,
                entry.pressure_mpa,
                json.dumps(list(entry.effective_trades), ensure_ascii=False),
                entry.acl_denied_count,
                1 if entry.cross_trade_blocked else 0,
                entry.epoch_revision,
                entry.config_hash,
                entry.checklist_status,
                entry.reason_code,
                entry.step_count,
                1 if entry.zero_revoked_citations else 0,
                1 if entry.zero_unauthorized_citations else 0,
                json.dumps(entry.payload, ensure_ascii=False, sort_keys=True),
                entry.created_at,
            ),
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


def insert_epoch_sync_event(conn: sqlite3.Connection, event: EpochSyncEvent) -> None:
    """Record a downstream config_hash propagation event."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(
            """
            INSERT INTO dossier_epoch_sync_events (
                epoch_revision, config_hash, action, detail, recorded_at
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (
                event.epoch_revision,
                event.config_hash,
                event.action,
                event.detail,
                event.recorded_at,
            ),
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


def fetch_recent_dossiers(conn: sqlite3.Connection, limit: int = 20) -> list[DossierAuditEntry]:
    """Fetch the most recent inspection dossier records ordered newest first."""
    rows = conn.execute(
        """
        SELECT * FROM inspection_dossiers
        ORDER BY id DESC
        LIMIT ?
        """,
        (max(1, int(limit)),),
    ).fetchall()
    result: list[DossierAuditEntry] = []
    for row in rows:
        result.append(
            DossierAuditEntry(
                dossier_id=row["dossier_id"],
                session_id=row["session_id"],
                inspector_id=row["inspector_id"],
                as_of_date=row["as_of_date"],
                raw_query=row["raw_query"],
                rewritten_query=row["rewritten_query"],
                equipment_type=row["equipment_type"],
                equipment_tag=row["equipment_tag"],
                pressure_mpa=row["pressure_mpa"],
                effective_trades=tuple(json.loads(row["effective_trades_json"])),
                acl_denied_count=int(row["acl_denied_count"]),
                cross_trade_blocked=bool(row["cross_trade_blocked"]),
                epoch_revision=int(row["epoch_revision"]),
                config_hash=row["config_hash"],
                checklist_status=row["checklist_status"],
                reason_code=row["reason_code"],
                step_count=int(row["step_count"]),
                zero_revoked_citations=bool(row["zero_revoked_citations"]),
                zero_unauthorized_citations=bool(row["zero_unauthorized_citations"]),
                created_at=row["created_at"],
                payload=json.loads(row["payload_json"]),
            )
        )
    return result


def fetch_epoch_sync_events(conn: sqlite3.Connection, limit: int = 50) -> list[EpochSyncEvent]:
    """Fetch recent epoch config_hash sync events recorded in M7."""
    rows = conn.execute(
        """
        SELECT epoch_revision, config_hash, action, detail, recorded_at
        FROM dossier_epoch_sync_events
        ORDER BY id DESC
        LIMIT ?
        """,
        (max(1, int(limit)),),
    ).fetchall()
    return [
        EpochSyncEvent(
            epoch_revision=int(r["epoch_revision"]),
            config_hash=r["config_hash"],
            action=r["action"],
            detail=r["detail"],
            recorded_at=r["recorded_at"],
        )
        for r in rows
    ]


def write_dossier_snapshot_atomic(
    output_path: str | Path,
    dossiers: list[DossierAuditEntry],
    events: list[EpochSyncEvent],
    latest_config_hash: str,
    latest_epoch_revision: int,
) -> Path:
    """Atomically write inspection dossier and epoch audit snapshot to JSON."""
    payload: dict[str, Any] = {
        "latest_epoch_revision": latest_epoch_revision,
        "latest_config_hash": latest_config_hash,
        "dossier_count": len(dossiers),
        "epoch_event_count": len(events),
        "dossiers": [d.to_dict() for d in dossiers],
        "epoch_sync_events": [e.to_dict() for e in events],
    }
    return atomic_write_json(output_path, payload)
