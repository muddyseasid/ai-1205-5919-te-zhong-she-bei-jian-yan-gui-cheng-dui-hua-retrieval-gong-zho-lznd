"""Data contracts for special equipment inspection dossier records and audit exports."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class EpochSyncEvent:
    """Audit event recorded whenever M6 broadcasts a new epoch config_hash to M7."""

    epoch_revision: int
    config_hash: str
    action: str
    detail: str
    recorded_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "epoch_revision": self.epoch_revision,
            "config_hash": self.config_hash,
            "action": self.action,
            "detail": self.detail,
            "recorded_at": self.recorded_at,
        }


@dataclass(frozen=True)
class DossierAuditEntry:
    """Persisted special equipment inspection query, ACL audit, and checklist dossier."""

    dossier_id: str
    session_id: str
    inspector_id: str
    as_of_date: str
    raw_query: str
    rewritten_query: str
    equipment_type: str | None
    equipment_tag: str | None
    pressure_mpa: float | None
    effective_trades: tuple[str, ...]
    acl_denied_count: int
    cross_trade_blocked: bool
    epoch_revision: int
    config_hash: str
    checklist_status: str
    reason_code: str
    step_count: int
    zero_revoked_citations: bool
    zero_unauthorized_citations: bool
    created_at: str
    payload: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "dossier_id": self.dossier_id,
            "session_id": self.session_id,
            "inspector_id": self.inspector_id,
            "as_of_date": self.as_of_date,
            "raw_query": self.raw_query,
            "rewritten_query": self.rewritten_query,
            "equipment_type": self.equipment_type,
            "equipment_tag": self.equipment_tag,
            "pressure_mpa": self.pressure_mpa,
            "effective_trades": list(self.effective_trades),
            "acl_denied_count": self.acl_denied_count,
            "cross_trade_blocked": self.cross_trade_blocked,
            "epoch_revision": self.epoch_revision,
            "config_hash": self.config_hash,
            "checklist_status": self.checklist_status,
            "reason_code": self.reason_code,
            "step_count": self.step_count,
            "zero_revoked_citations": self.zero_revoked_citations,
            "zero_unauthorized_citations": self.zero_unauthorized_citations,
            "created_at": self.created_at,
            "payload": self.payload,
        }


@dataclass(frozen=True)
class DossierExportSummary:
    """Result returned after atomically exporting inspection audit dossiers to JSON."""

    output_path: str
    exported_dossiers: int
    exported_epoch_events: int
    latest_config_hash: str
    latest_epoch_revision: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "output_path": self.output_path,
            "exported_dossiers": self.exported_dossiers,
            "exported_epoch_events": self.exported_epoch_events,
            "latest_config_hash": self.latest_config_hash,
            "latest_epoch_revision": self.latest_epoch_revision,
        }
