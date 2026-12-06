"""Data contracts for TSG/NB/T standard supersession DAG and effective-date intervals."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class StandardEpochRecord:
    """Single versioned special equipment regulation or test standard."""

    standard_id: str
    family: str
    version: str
    title: str
    status: str  # ACTIVE, SUPERSEDED, REVOKED, DRAFT
    effective_from: str
    effective_until: str | None = None
    supersedes_id: str | None = None

    def is_effective_on(self, as_of_date: str) -> bool:
        """Check half-open interval [effective_from, effective_until) containment."""
        if self.status != "ACTIVE":
            return False
        if as_of_date < self.effective_from:
            return False
        if self.effective_until is not None and as_of_date >= self.effective_until:
            return False
        return True

    def to_dict(self) -> dict[str, Any]:
        return {
            "standard_id": self.standard_id,
            "family": self.family,
            "version": self.version,
            "title": self.title,
            "status": self.status,
            "effective_from": self.effective_from,
            "effective_until": self.effective_until,
            "supersedes_id": self.supersedes_id,
        }


@dataclass(frozen=True)
class IntervalOverlapConflict:
    """Conflict report when two active standards in the same family overlap in time."""

    family: str
    standard_a: str
    standard_b: str
    overlap_start: str
    overlap_end: str | None
    reason_code: str = "ERR_EFFECTIVE_INTERVAL_OVERLAP"

    def to_dict(self) -> dict[str, Any]:
        return {
            "family": self.family,
            "standard_a": self.standard_a,
            "standard_b": self.standard_b,
            "overlap_start": self.overlap_start,
            "overlap_end": self.overlap_end,
            "reason_code": self.reason_code,
        }


@dataclass(frozen=True)
class LineageResolution:
    """Resolution trace mapping a queried standard to its active successor."""

    queried_standard_id: str
    resolved_standard_id: str | None
    is_active: bool
    status: str
    lineage_chain: tuple[str, ...]
    epoch_config_hash: str
    reason_code: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "queried_standard_id": self.queried_standard_id,
            "resolved_standard_id": self.resolved_standard_id,
            "is_active": self.is_active,
            "status": self.status,
            "lineage_chain": list(self.lineage_chain),
            "epoch_config_hash": self.epoch_config_hash,
            "reason_code": self.reason_code,
        }


@dataclass(frozen=True)
class SupersedeValidationReport:
    """Structural DAG and half-open interval validation summary."""

    valid: bool
    cycles: tuple[tuple[str, ...], ...] = field(default_factory=tuple)
    overlaps: tuple[IntervalOverlapConflict, ...] = field(default_factory=tuple)
    topological_order: tuple[str, ...] = field(default_factory=tuple)
    epoch_config_hash: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "valid": self.valid,
            "cycles": [list(c) for c in self.cycles],
            "overlaps": [o.to_dict() for o in self.overlaps],
            "topological_order": list(self.topological_order),
            "epoch_config_hash": self.epoch_config_hash,
        }
