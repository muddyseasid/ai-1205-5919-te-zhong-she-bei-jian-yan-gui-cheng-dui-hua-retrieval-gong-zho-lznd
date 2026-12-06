"""Service facade for M7 inspection checklist audit journal and atomic JSON export."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from boiler_inspect_rag.core import default_db_path, open_wal_connection
from boiler_inspect_rag.evidence_span_verifier import ChecklistVerificationReport
from boiler_inspect_rag.pressure_clause_search import SearchResponse
from boiler_inspect_rag.trade_role_acl_gate import AclGateDecision
from boiler_inspect_rag.vessel_turn_resolver import TurnResolutionResult

from .contracts import DossierAuditEntry, DossierExportSummary, EpochSyncEvent
from .dossier_journal import (
    fetch_epoch_sync_events,
    fetch_recent_dossiers,
    init_dossier_tables,
    insert_dossier_entry,
    insert_epoch_sync_event,
    write_dossier_snapshot_atomic,
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class BoilerRagDossierService:
    """Persist verified inspection checklists, ACL blocks, and epoch sync audits."""

    def __init__(self, db_path: str | Path | None = None, initial_config_hash: str = "") -> None:
        self._db_path = Path(db_path) if db_path is not None else default_db_path()
        self._conn = open_wal_connection(self._db_path)
        init_dossier_tables(self._conn)
        self._active_config_hash = initial_config_hash
        self._active_revision = 1
        self._circuit_open = False

    def close(self) -> None:
        self._conn.close()

    @property
    def active_config_hash(self) -> str:
        return self._active_config_hash

    @property
    def active_revision(self) -> int:
        return self._active_revision

    @property
    def circuit_open(self) -> bool:
        return self._circuit_open

    def sync_epoch_hash(
        self,
        new_config_hash: str,
        new_revision: int,
        action: str = "EPOCH_SYNC",
        detail: str = "",
        circuit_open: bool = False,
    ) -> EpochSyncEvent:
        """Accept epoch config_hash broadcast from M6 and persist audit event."""
        self._active_config_hash = new_config_hash
        self._active_revision = new_revision
        self._circuit_open = circuit_open
        event = EpochSyncEvent(
            epoch_revision=new_revision,
            config_hash=new_config_hash,
            action=action,
            detail=detail,
            recorded_at=_utc_now_iso(),
        )
        insert_epoch_sync_event(self._conn, event)
        return event

    def record_inspection_dossier(
        self,
        session_id: str,
        inspector_id: str,
        as_of_date: str,
        turn_result: TurnResolutionResult,
        acl_decision: AclGateDecision,
        search_response: SearchResponse,
        checklist_report: ChecklistVerificationReport,
        dossier_id: str | None = None,
    ) -> DossierAuditEntry:
        """Persist a full inspection query and verification checklist dossier."""
        did = dossier_id or f"DOS-{uuid.uuid4().hex[:12].upper()}"
        eq = turn_result.equipment_state
        effective_hash = self._active_config_hash or search_response.epoch_config_hash
        effective_rev = self._active_revision if self._active_config_hash else search_response.epoch_revision

        payload: dict[str, Any] = {
            "turn_resolution": turn_result.to_dict(),
            "acl_decision": acl_decision.to_dict(),
            "search_response": search_response.to_dict(),
            "checklist": checklist_report.to_dict(),
            "circuit_open": self._circuit_open,
        }
        entry = DossierAuditEntry(
            dossier_id=did,
            session_id=session_id,
            inspector_id=inspector_id,
            as_of_date=as_of_date,
            raw_query=turn_result.raw_query,
            rewritten_query=turn_result.rewritten_query,
            equipment_type=eq.equipment_type,
            equipment_tag=eq.equipment_tag,
            pressure_mpa=eq.pressure_mpa,
            effective_trades=acl_decision.effective_trades,
            acl_denied_count=len(acl_decision.denied_clauses),
            cross_trade_blocked=acl_decision.cross_trade_intent_blocked,
            epoch_revision=effective_rev,
            config_hash=effective_hash,
            checklist_status=checklist_report.status,
            reason_code=checklist_report.reason_code,
            step_count=len(checklist_report.steps),
            zero_revoked_citations=checklist_report.zero_revoked_citations,
            zero_unauthorized_citations=checklist_report.zero_unauthorized_citations,
            created_at=_utc_now_iso(),
            payload=payload,
        )
        insert_dossier_entry(self._conn, entry)
        return entry

    def list_recent_dossiers(self, limit: int = 20) -> list[DossierAuditEntry]:
        """Return recent inspection dossiers ordered newest first."""
        return fetch_recent_dossiers(self._conn, limit=limit)

    def list_epoch_events(self, limit: int = 50) -> list[EpochSyncEvent]:
        """Return recorded epoch hash sync audit events."""
        return fetch_epoch_sync_events(self._conn, limit=limit)

    def export_snapshot(self, output_path: str | Path, limit: int = 100) -> DossierExportSummary:
        """Atomically export recent dossiers and epoch audit events to a JSON file."""
        dossiers = self.list_recent_dossiers(limit=limit)
        events = self.list_epoch_events(limit=limit)
        dest = write_dossier_snapshot_atomic(
            output_path=output_path,
            dossiers=dossiers,
            events=events,
            latest_config_hash=self._active_config_hash,
            latest_epoch_revision=self._active_revision,
        )
        return DossierExportSummary(
            output_path=str(dest),
            exported_dossiers=len(dossiers),
            exported_epoch_events=len(events),
            latest_config_hash=self._active_config_hash,
            latest_epoch_revision=self._active_revision,
        )
