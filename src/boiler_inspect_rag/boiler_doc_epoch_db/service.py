"""Service facade for M6 WAL epoch management and config_hash propagation."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Sequence

from boiler_inspect_rag.boiler_rag_dossier import BoilerRagDossierService
from boiler_inspect_rag.core import default_db_path, load_sample_corpus, open_wal_connection
from boiler_inspect_rag.pressure_clause_search import PressureClauseSearchService
from boiler_inspect_rag.standard_supersede_dag import StandardSupersedeDagService

from .contracts import (
    EpochMutationResult,
    EpochPublishRequest,
    EpochRollbackRequest,
    EpochSnapshot,
)
from .epoch_wal_db import (
    apply_circuit_breaker_tx,
    apply_rollback_tx,
    apply_supersede_tx,
    init_and_seed_epoch_db,
    read_epoch_snapshot,
)


class BoilerDocEpochDbService:
    """Manage authoritative standard epochs in SQLite WAL and broadcast config_hash."""

    def __init__(
        self,
        db_path: str | Path | None = None,
        initial_standards: Sequence[dict[str, Any]] | None = None,
        supersede_service: StandardSupersedeDagService | None = None,
        search_service: PressureClauseSearchService | None = None,
        dossier_service: BoilerRagDossierService | None = None,
    ) -> None:
        self._db_path = Path(db_path) if db_path is not None else default_db_path()
        self._conn = open_wal_connection(self._db_path)
        seed_data = load_sample_corpus().get("standards", []) if initial_standards is None else list(initial_standards)
        snap = init_and_seed_epoch_db(self._conn, seed_data)

        self._supersede_service = supersede_service
        self._search_service = search_service
        self._dossier_service = dossier_service
        self._broadcast_state(snap, action="INITIAL_SYNC", detail="Initial WAL epoch sync")

    def close(self) -> None:
        self._conn.close()

    def attach_downstream(
        self,
        supersede_service: StandardSupersedeDagService | None = None,
        search_service: PressureClauseSearchService | None = None,
        dossier_service: BoilerRagDossierService | None = None,
    ) -> None:
        """Attach downstream M3, M4, M7 services for automatic config_hash invalidation."""
        if supersede_service is not None:
            self._supersede_service = supersede_service
        if search_service is not None:
            self._search_service = search_service
        if dossier_service is not None:
            self._dossier_service = dossier_service
        snap = self.get_current_snapshot()
        self._broadcast_state(snap, action="ATTACH_SYNC", detail="Downstream modules attached")

    def _broadcast_state(self, snap: EpochSnapshot, action: str, detail: str) -> tuple[str, ...]:
        propagated: list[str] = []
        if self._supersede_service is not None:
            self._supersede_service.sync_epoch_state(
                epoch_config_hash=snap.config_hash,
                epoch_revision=snap.revision,
                standards=snap.standards,
            )
            propagated.append("standard_supersede_dag")
        if self._search_service is not None:
            self._search_service.sync_epoch_hash(
                new_config_hash=snap.config_hash,
                new_revision=snap.revision,
            )
            propagated.append("pressure_clause_search")
        if self._dossier_service is not None:
            self._dossier_service.sync_epoch_hash(
                new_config_hash=snap.config_hash,
                new_revision=snap.revision,
                action=action,
                detail=detail,
                circuit_open=snap.circuit_open,
            )
            propagated.append("boiler_rag_dossier")
        return tuple(propagated)

    def get_current_snapshot(self) -> EpochSnapshot:
        """Read current revision, config_hash, circuit_open, and standard rows from WAL."""
        return read_epoch_snapshot(self._conn)

    def list_history_revisions(self) -> list[dict[str, Any]]:
        """List historical epoch revision records persisted in SQLite WAL."""
        rows = self._conn.execute(
            "SELECT revision, config_hash, circuit_open, action, reason, created_at FROM epoch_history_snapshots ORDER BY revision ASC"
        ).fetchall()
        return [
            {
                "revision": int(r["revision"]),
                "config_hash": r["config_hash"],
                "circuit_open": bool(r["circuit_open"]),
                "action": r["action"],
                "reason": r["reason"],
                "created_at": r["created_at"],
            }
            for r in rows
        ]

    def supersede_standard(self, request: EpochPublishRequest) -> EpochMutationResult:
        """Supersede an old standard with a new version under optimistic locking."""
        before_snap, after_snap = apply_supersede_tx(self._conn, request)
        detail = f"{request.old_standard_id} -> {request.new_standard_id} ({request.reason})"
        propagated = self._broadcast_state(after_snap, action="SUPERSEDE_DOC", detail=detail)
        return EpochMutationResult(
            action="SUPERSEDE_DOC",
            previous_revision=before_snap.revision,
            new_revision=after_snap.revision,
            previous_config_hash=before_snap.config_hash,
            new_config_hash=after_snap.config_hash,
            circuit_open=after_snap.circuit_open,
            propagated_modules=propagated,
            standards=after_snap.standards,
        )

    def rollback_to_revision(self, request: EpochRollbackRequest) -> EpochMutationResult:
        """Roll back standards to a prior revision under optimistic locking."""
        before_snap, after_snap = apply_rollback_tx(self._conn, request)
        detail = f"rollback to rev {request.target_revision} ({request.reason})"
        propagated = self._broadcast_state(after_snap, action="ROLLBACK_DOC", detail=detail)
        return EpochMutationResult(
            action="ROLLBACK_DOC",
            previous_revision=before_snap.revision,
            new_revision=after_snap.revision,
            previous_config_hash=before_snap.config_hash,
            new_config_hash=after_snap.config_hash,
            circuit_open=after_snap.circuit_open,
            propagated_modules=propagated,
            standards=after_snap.standards,
        )

    def set_circuit_breaker(
        self,
        expected_revision: int,
        circuit_open: bool,
        reason: str = "CIRCUIT_BREAKER_TRIGGERED",
    ) -> EpochMutationResult:
        """Trip or reset the circuit breaker and propagate updated config_hash across modules."""
        before_snap, after_snap = apply_circuit_breaker_tx(
            self._conn,
            expected_revision=expected_revision,
            circuit_open=circuit_open,
            reason=reason,
        )
        action = "CIRCUIT_OPEN" if circuit_open else "CIRCUIT_CLOSE"
        propagated = self._broadcast_state(after_snap, action=action, detail=reason)
        return EpochMutationResult(
            action=action,
            previous_revision=before_snap.revision,
            new_revision=after_snap.revision,
            previous_config_hash=before_snap.config_hash,
            new_config_hash=after_snap.config_hash,
            circuit_open=after_snap.circuit_open,
            propagated_modules=propagated,
            standards=after_snap.standards,
        )
