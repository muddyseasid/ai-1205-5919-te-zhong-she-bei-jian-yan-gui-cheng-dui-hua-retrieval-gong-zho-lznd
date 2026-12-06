"""Data contracts for SQLite WAL standard epoch mutations and hash broadcasts."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class EpochPublishRequest:
    """Optimistic-lock request to supersede an active standard with a new version."""

    old_standard_id: str
    new_standard_id: str
    expected_revision: int
    effective_from: str
    reason: str = "REGULATION_SUPERSEDED"
    new_title: str | None = None
    new_family: str | None = None
    new_version: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "old_standard_id": self.old_standard_id,
            "new_standard_id": self.new_standard_id,
            "expected_revision": self.expected_revision,
            "effective_from": self.effective_from,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class EpochRollbackRequest:
    """Optimistic-lock request to roll back standard states to an earlier revision."""

    target_revision: int
    expected_revision: int
    reason: str = "ROLLBACK_TO_PRIOR_EPOCH"

    def to_dict(self) -> dict[str, Any]:
        return {
            "target_revision": self.target_revision,
            "expected_revision": self.expected_revision,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class EpochSnapshot:
    """Authoritative epoch state persisted in SQLite WAL."""

    revision: int
    config_hash: str
    circuit_open: bool
    updated_at: str
    standards: tuple[dict[str, Any], ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "revision": self.revision,
            "config_hash": self.config_hash,
            "circuit_open": self.circuit_open,
            "updated_at": self.updated_at,
            "standard_count": len(self.standards),
            "standards": list(self.standards),
        }


@dataclass(frozen=True)
class EpochMutationResult:
    """Result of a supersede, rollback, or circuit-breaker WAL transaction and broadcast."""

    action: str
    previous_revision: int
    new_revision: int
    previous_config_hash: str
    new_config_hash: str
    circuit_open: bool
    propagated_modules: tuple[str, ...]
    standards: tuple[dict[str, Any], ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "previous_revision": self.previous_revision,
            "new_revision": self.new_revision,
            "previous_config_hash": self.previous_config_hash,
            "new_config_hash": self.new_config_hash,
            "circuit_open": self.circuit_open,
            "propagated_modules": list(self.propagated_modules),
            "standards": list(self.standards),
        }
