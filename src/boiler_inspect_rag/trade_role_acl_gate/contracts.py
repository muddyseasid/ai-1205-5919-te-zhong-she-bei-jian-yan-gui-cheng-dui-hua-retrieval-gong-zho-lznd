"""Data contracts for special equipment inspector trade ACL gating."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class InspectorCredential:
    """Certified special equipment inspector credential and active trade scopes."""

    inspector_id: str
    certified_trades: tuple[str, ...]
    credential_status: str = "ACTIVE"
    valid_until: str = "2099-12-31"
    max_security_tier: str = "INTERNAL_TECH"
    name: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "inspector_id": self.inspector_id,
            "name": self.name,
            "certified_trades": list(self.certified_trades),
            "credential_status": self.credential_status,
            "valid_until": self.valid_until,
            "max_security_tier": self.max_security_tier,
        }


@dataclass(frozen=True)
class ClauseSecurityMeta:
    """Security and trade-authorization metadata attached to a regulation clause."""

    clause_id: str
    standard_id: str
    allowed_trades: tuple[str, ...]
    security_tier: str
    equipment_types: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "clause_id": self.clause_id,
            "standard_id": self.standard_id,
            "allowed_trades": list(self.allowed_trades),
            "security_tier": self.security_tier,
            "equipment_types": list(self.equipment_types),
        }


@dataclass(frozen=True)
class AclDeniedClause:
    """Audit record for a clause blocked before retrieval/ranking."""

    clause_id: str
    standard_id: str
    required_trades: tuple[str, ...]
    clause_security_tier: str
    reason_code: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "clause_id": self.clause_id,
            "standard_id": self.standard_id,
            "required_trades": list(self.required_trades),
            "clause_security_tier": self.clause_security_tier,
            "reason_code": self.reason_code,
        }


@dataclass(frozen=True)
class AclGateDecision:
    """Pre-retrieval ACL gate decision with permitted and blocked clause IDs."""

    credential_valid: bool
    reason_code: str
    effective_trades: tuple[str, ...]
    authorized_clause_ids: tuple[str, ...]
    denied_clauses: tuple[AclDeniedClause, ...] = field(default_factory=tuple)
    cross_trade_intent_blocked: bool = False
    blocked_intent_trades: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "credential_valid": self.credential_valid,
            "reason_code": self.reason_code,
            "effective_trades": list(self.effective_trades),
            "authorized_clause_ids": list(self.authorized_clause_ids),
            "denied_count": len(self.denied_clauses),
            "denied_clauses": [item.to_dict() for item in self.denied_clauses],
            "cross_trade_intent_blocked": self.cross_trade_intent_blocked,
            "blocked_intent_trades": list(self.blocked_intent_trades),
        }
