"""SQLite WAL BEGIN IMMEDIATE optimistic-lock transactions for standard epoch management."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from typing import Any, Sequence

from boiler_inspect_rag.core import (
    BoilerInspectError,
    StaleRevisionError,
    compute_canonical_hash,
)
from boiler_inspect_rag.standard_supersede_dag import StandardSupersedeDagService

from .contracts import EpochPublishRequest, EpochRollbackRequest, EpochSnapshot

_EPOCH_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS standard_epochs (
    standard_id TEXT PRIMARY KEY,
    family TEXT NOT NULL,
    version TEXT NOT NULL,
    title TEXT NOT NULL,
    status TEXT NOT NULL,
    effective_from TEXT NOT NULL,
    effective_until TEXT,
    supersedes_id TEXT
);

CREATE TABLE IF NOT EXISTS epoch_meta (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    revision INTEGER NOT NULL,
    config_hash TEXT NOT NULL,
    circuit_open INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS epoch_history_snapshots (
    revision INTEGER PRIMARY KEY,
    config_hash TEXT NOT NULL,
    circuit_open INTEGER NOT NULL,
    action TEXT NOT NULL,
    reason TEXT NOT NULL,
    standards_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def compute_epoch_config_hash(standards: Sequence[dict[str, Any]], circuit_open: bool) -> str:
    """Compute canonical SHA-256 config_hash over sorted standard epochs and circuit state."""
    ordered = sorted(standards, key=lambda item: str(item["standard_id"]))
    return compute_canonical_hash({"standards": ordered, "circuit_open": bool(circuit_open)})


def _row_to_standard_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "standard_id": row["standard_id"],
        "family": row["family"],
        "version": row["version"],
        "title": row["title"],
        "status": row["status"],
        "effective_from": row["effective_from"],
        "effective_until": row["effective_until"],
        "supersedes_id": row["supersedes_id"],
    }


def init_and_seed_epoch_db(
    conn: sqlite3.Connection,
    initial_standards: Sequence[dict[str, Any]],
) -> EpochSnapshot:
    """Create WAL epoch tables and seed baseline standards if uninitialized."""
    conn.executescript(_EPOCH_SCHEMA_SQL)
    conn.execute("BEGIN IMMEDIATE")
    try:
        meta = conn.execute("SELECT revision, config_hash, circuit_open, updated_at FROM epoch_meta WHERE id = 1").fetchone()
        if meta is not None:
            rows = conn.execute("SELECT * FROM standard_epochs ORDER BY standard_id").fetchall()
            stds = tuple(_row_to_standard_dict(r) for r in rows)
            conn.execute("COMMIT")
            return EpochSnapshot(
                revision=int(meta["revision"]),
                config_hash=meta["config_hash"],
                circuit_open=bool(meta["circuit_open"]),
                updated_at=meta["updated_at"],
                standards=stds,
            )

        now = _utc_now_iso()
        norm_stds: list[dict[str, Any]] = []
        for item in initial_standards:
            rec = {
                "standard_id": str(item["standard_id"]),
                "family": str(item["family"]),
                "version": str(item.get("version", "")),
                "title": str(item.get("title", "")),
                "status": str(item.get("status", "ACTIVE")).upper(),
                "effective_from": str(item["effective_from"]),
                "effective_until": item.get("effective_until"),
                "supersedes_id": item.get("supersedes_id"),
            }
            norm_stds.append(rec)
            conn.execute(
                """
                INSERT INTO standard_epochs (
                    standard_id, family, version, title, status, effective_from, effective_until, supersedes_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rec["standard_id"],
                    rec["family"],
                    rec["version"],
                    rec["title"],
                    rec["status"],
                    rec["effective_from"],
                    rec["effective_until"],
                    rec["supersedes_id"],
                ),
            )

        norm_stds.sort(key=lambda r: r["standard_id"])
        cfg_hash = compute_epoch_config_hash(norm_stds, circuit_open=False)
        conn.execute(
            "INSERT INTO epoch_meta (id, revision, config_hash, circuit_open, updated_at) VALUES (1, 1, ?, 0, ?)",
            (cfg_hash, now),
        )
        conn.execute(
            """
            INSERT INTO epoch_history_snapshots (
                revision, config_hash, circuit_open, action, reason, standards_json, created_at
            ) VALUES (1, ?, 0, 'INITIAL_SEED', 'Baseline TSG/NBT corpus seeded', ?, ?)
            """,
            (cfg_hash, json.dumps(norm_stds, ensure_ascii=False, sort_keys=True), now),
        )
        conn.execute("COMMIT")
        return EpochSnapshot(
            revision=1,
            config_hash=cfg_hash,
            circuit_open=False,
            updated_at=now,
            standards=tuple(norm_stds),
        )
    except Exception:
        conn.execute("ROLLBACK")
        raise


def read_epoch_snapshot(conn: sqlite3.Connection) -> EpochSnapshot:
    """Read current authoritative revision, config_hash, and standard records."""
    meta = conn.execute("SELECT revision, config_hash, circuit_open, updated_at FROM epoch_meta WHERE id = 1").fetchone()
    if meta is None:
        raise BoilerInspectError("ERR_EPOCH_NOT_INITIALIZED", "epoch_meta table is empty")
    rows = conn.execute("SELECT * FROM standard_epochs ORDER BY standard_id").fetchall()
    return EpochSnapshot(
        revision=int(meta["revision"]),
        config_hash=meta["config_hash"],
        circuit_open=bool(meta["circuit_open"]),
        updated_at=meta["updated_at"],
        standards=tuple(_row_to_standard_dict(r) for r in rows),
    )


def apply_supersede_tx(
    conn: sqlite3.Connection,
    req: EpochPublishRequest,
) -> tuple[EpochSnapshot, EpochSnapshot]:
    """Execute BEGIN IMMEDIATE optimistic-lock supersession transaction."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        meta = conn.execute("SELECT revision, config_hash, circuit_open, updated_at FROM epoch_meta WHERE id = 1").fetchone()
        if meta is None:
            raise BoilerInspectError("ERR_EPOCH_NOT_INITIALIZED", "epoch_meta missing")
        cur_rev = int(meta["revision"])
        cur_hash = str(meta["config_hash"])
        circuit_open = bool(meta["circuit_open"])

        if req.expected_revision != cur_rev:
            raise StaleRevisionError(
                code="ERR_STALE_REVISION",
                message=f"Stale revision {req.expected_revision}; current revision is {cur_rev}",
                details={"expected_revision": req.expected_revision, "current_revision": cur_rev},
            )

        rows = conn.execute("SELECT * FROM standard_epochs ORDER BY standard_id").fetchall()
        before_stds = tuple(_row_to_standard_dict(r) for r in rows)
        by_id = {r["standard_id"]: dict(r) for r in before_stds}

        old_rec = by_id.get(req.old_standard_id)
        if old_rec is None:
            raise BoilerInspectError(
                "ERR_UNKNOWN_STANDARD",
                f"Cannot supersede unknown standard {req.old_standard_id}",
            )

        old_rec["status"] = "SUPERSEDED"
        old_rec["effective_until"] = req.effective_from

        if req.new_standard_id in by_id:
            new_rec = by_id[req.new_standard_id]
            new_rec["status"] = "ACTIVE"
            new_rec["effective_from"] = req.effective_from
            new_rec["effective_until"] = None
            new_rec["supersedes_id"] = req.old_standard_id
            if req.new_title:
                new_rec["title"] = req.new_title
        else:
            by_id[req.new_standard_id] = {
                "standard_id": req.new_standard_id,
                "family": req.new_family or old_rec["family"],
                "version": req.new_version or "revised",
                "title": req.new_title or f"{old_rec['title']}（替代版）",
                "status": "ACTIVE",
                "effective_from": req.effective_from,
                "effective_until": None,
                "supersedes_id": req.old_standard_id,
            }

        after_stds = sorted(by_id.values(), key=lambda item: item["standard_id"])
        # Validate DAG acyclicity and half-open intervals via M3 before committing
        validator = StandardSupersedeDagService(after_stds)
        validator.validate_graph(raise_on_error=True)

        new_rev = cur_rev + 1
        new_hash = compute_epoch_config_hash(after_stds, circuit_open=circuit_open)
        now = _utc_now_iso()

        cur = conn.execute(
            "UPDATE epoch_meta SET revision = ?, config_hash = ?, updated_at = ? WHERE id = 1 AND revision = ?",
            (new_rev, new_hash, now, req.expected_revision),
        )
        if cur.rowcount != 1:
            raise StaleRevisionError(
                code="ERR_STALE_REVISION",
                message="Optimistic lock update failed on epoch_meta",
                details={"expected_revision": req.expected_revision},
            )

        for rec in after_stds:
            conn.execute(
                """
                INSERT INTO standard_epochs (
                    standard_id, family, version, title, status, effective_from, effective_until, supersedes_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(standard_id) DO UPDATE SET
                    family = excluded.family,
                    version = excluded.version,
                    title = excluded.title,
                    status = excluded.status,
                    effective_from = excluded.effective_from,
                    effective_until = excluded.effective_until,
                    supersedes_id = excluded.supersedes_id
                """,
                (
                    rec["standard_id"],
                    rec["family"],
                    rec["version"],
                    rec["title"],
                    rec["status"],
                    rec["effective_from"],
                    rec["effective_until"],
                    rec["supersedes_id"],
                ),
            )

        conn.execute(
            """
            INSERT INTO epoch_history_snapshots (
                revision, config_hash, circuit_open, action, reason, standards_json, created_at
            ) VALUES (?, ?, ?, 'SUPERSEDE_DOC', ?, ?, ?)
            """,
            (new_rev, new_hash, 1 if circuit_open else 0, req.reason, json.dumps(after_stds, ensure_ascii=False, sort_keys=True), now),
        )
        conn.execute("COMMIT")
        before_snap = EpochSnapshot(cur_rev, cur_hash, circuit_open, str(meta["updated_at"]), before_stds)
        after_snap = EpochSnapshot(new_rev, new_hash, circuit_open, now, tuple(after_stds))
        return before_snap, after_snap
    except Exception:
        conn.execute("ROLLBACK")
        raise


def apply_rollback_tx(
    conn: sqlite3.Connection,
    req: EpochRollbackRequest,
) -> tuple[EpochSnapshot, EpochSnapshot]:
    """Roll back standard epochs to an earlier historical revision with optimistic lock."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        meta = conn.execute("SELECT revision, config_hash, circuit_open, updated_at FROM epoch_meta WHERE id = 1").fetchone()
        if meta is None:
            raise BoilerInspectError("ERR_EPOCH_NOT_INITIALIZED", "epoch_meta missing")
        cur_rev = int(meta["revision"])
        cur_hash = str(meta["config_hash"])
        cur_circuit = bool(meta["circuit_open"])

        if req.expected_revision != cur_rev:
            raise StaleRevisionError(
                code="ERR_STALE_REVISION",
                message=f"Stale revision {req.expected_revision}; current revision is {cur_rev}",
                details={"expected_revision": req.expected_revision, "current_revision": cur_rev},
            )

        target_row = conn.execute(
            "SELECT standards_json, circuit_open FROM epoch_history_snapshots WHERE revision = ?",
            (req.target_revision,),
        ).fetchone()
        if target_row is None:
            raise BoilerInspectError(
                "ERR_TARGET_REVISION_NOT_FOUND",
                f"Historical epoch revision {req.target_revision} does not exist",
            )

        before_rows = conn.execute("SELECT * FROM standard_epochs ORDER BY standard_id").fetchall()
        before_stds = tuple(_row_to_standard_dict(r) for r in before_rows)

        restored_stds = sorted(json.loads(target_row["standards_json"]), key=lambda item: item["standard_id"])
        restored_circuit = bool(target_row["circuit_open"])
        new_rev = cur_rev + 1
        new_hash = compute_epoch_config_hash(restored_stds, circuit_open=restored_circuit)
        now = _utc_now_iso()

        cur = conn.execute(
            "UPDATE epoch_meta SET revision = ?, config_hash = ?, circuit_open = ?, updated_at = ? WHERE id = 1 AND revision = ?",
            (new_rev, new_hash, 1 if restored_circuit else 0, now, req.expected_revision),
        )
        if cur.rowcount != 1:
            raise StaleRevisionError(
                code="ERR_STALE_REVISION",
                message="Optimistic lock update failed on rollback",
                details={"expected_revision": req.expected_revision},
            )

        conn.execute("DELETE FROM standard_epochs")
        for rec in restored_stds:
            conn.execute(
                """
                INSERT INTO standard_epochs (
                    standard_id, family, version, title, status, effective_from, effective_until, supersedes_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rec["standard_id"],
                    rec["family"],
                    rec["version"],
                    rec["title"],
                    rec["status"],
                    rec["effective_from"],
                    rec["effective_until"],
                    rec["supersedes_id"],
                ),
            )

        conn.execute(
            """
            INSERT INTO epoch_history_snapshots (
                revision, config_hash, circuit_open, action, reason, standards_json, created_at
            ) VALUES (?, ?, ?, 'ROLLBACK_DOC', ?, ?, ?)
            """,
            (new_rev, new_hash, 1 if restored_circuit else 0, req.reason, json.dumps(restored_stds, ensure_ascii=False, sort_keys=True), now),
        )
        conn.execute("COMMIT")
        before_snap = EpochSnapshot(cur_rev, cur_hash, cur_circuit, str(meta["updated_at"]), before_stds)
        after_snap = EpochSnapshot(new_rev, new_hash, restored_circuit, now, tuple(restored_stds))
        return before_snap, after_snap
    except Exception:
        conn.execute("ROLLBACK")
        raise


def apply_circuit_breaker_tx(
    conn: sqlite3.Connection,
    expected_revision: int,
    circuit_open: bool,
    reason: str = "CIRCUIT_BREAKER_TOGGLE",
) -> tuple[EpochSnapshot, EpochSnapshot]:
    """Toggle circuit breaker state in WAL with optimistic lock and recompute config_hash."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        meta = conn.execute("SELECT revision, config_hash, circuit_open, updated_at FROM epoch_meta WHERE id = 1").fetchone()
        if meta is None:
            raise BoilerInspectError("ERR_EPOCH_NOT_INITIALIZED", "epoch_meta missing")
        cur_rev = int(meta["revision"])
        cur_hash = str(meta["config_hash"])
        cur_circuit = bool(meta["circuit_open"])

        if expected_revision != cur_rev:
            raise StaleRevisionError(
                code="ERR_STALE_REVISION",
                message=f"Stale revision {expected_revision}; current revision is {cur_rev}",
                details={"expected_revision": expected_revision, "current_revision": cur_rev},
            )

        rows = conn.execute("SELECT * FROM standard_epochs ORDER BY standard_id").fetchall()
        stds = [_row_to_standard_dict(r) for r in rows]
        new_rev = cur_rev + 1
        new_hash = compute_epoch_config_hash(stds, circuit_open=circuit_open)
        now = _utc_now_iso()

        cur = conn.execute(
            "UPDATE epoch_meta SET revision = ?, config_hash = ?, circuit_open = ?, updated_at = ? WHERE id = 1 AND revision = ?",
            (new_rev, new_hash, 1 if circuit_open else 0, now, expected_revision),
        )
        if cur.rowcount != 1:
            raise StaleRevisionError(
                code="ERR_STALE_REVISION",
                message="Optimistic lock update failed on circuit breaker",
                details={"expected_revision": expected_revision},
            )

        conn.execute(
            """
            INSERT INTO epoch_history_snapshots (
                revision, config_hash, circuit_open, action, reason, standards_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                new_rev,
                new_hash,
                1 if circuit_open else 0,
                "CIRCUIT_OPEN" if circuit_open else "CIRCUIT_CLOSE",
                reason,
                json.dumps(stds, ensure_ascii=False, sort_keys=True),
                now,
            ),
        )
        conn.execute("COMMIT")
        before_snap = EpochSnapshot(cur_rev, cur_hash, cur_circuit, str(meta["updated_at"]), tuple(stds))
        after_snap = EpochSnapshot(new_rev, new_hash, circuit_open, now, tuple(stds))
        return before_snap, after_snap
    except Exception:
        conn.execute("ROLLBACK")
        raise
