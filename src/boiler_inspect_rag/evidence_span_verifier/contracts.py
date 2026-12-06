"""Data contracts for sentence-by-sentence inspection checklist span grounding."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class ChecklistStep:
    """Single sentence-level inspection verification step with exact clause citation."""

    step_no: int
    clause_id: str
    standard_id: str
    section_code: str
    inspection_action: str
    acceptance_metric: str
    pressure_note: str
    evidence_quote: str
    span_start: int
    span_end: int
    byte_start: int
    byte_end: int
    calibrated_prob: float
    acl_verified: bool = False
    standard_active_verified: bool = False
    span_verified: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "step_no": self.step_no,
            "clause_id": self.clause_id,
            "standard_id": self.standard_id,
            "section_code": self.section_code,
            "inspection_action": self.inspection_action,
            "acceptance_metric": self.acceptance_metric,
            "pressure_note": self.pressure_note,
            "evidence_quote": self.evidence_quote,
            "span_start": self.span_start,
            "span_end": self.span_end,
            "byte_start": self.byte_start,
            "byte_end": self.byte_end,
            "calibrated_prob": round(self.calibrated_prob, 6),
            "acl_verified": self.acl_verified,
            "standard_active_verified": self.standard_active_verified,
            "span_verified": self.span_verified,
        }


@dataclass(frozen=True)
class CitationRejection:
    """Audit detail for a citation blocked by span, ACL, or standard-status verification."""

    clause_id: str
    standard_id: str
    reason_code: str
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "clause_id": self.clause_id,
            "standard_id": self.standard_id,
            "reason_code": self.reason_code,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class ChecklistVerificationReport:
    """Verified sentence-by-sentence inspection checklist and zero-violation audit."""

    status: str  # VERIFIED, BLOCKED_ACL, OOD_ABSTAIN, EMPTY_CORPUS, VERIFICATION_FAILED
    reason_code: str
    steps: tuple[ChecklistStep, ...] = field(default_factory=tuple)
    rejections: tuple[CitationRejection, ...] = field(default_factory=tuple)
    zero_revoked_citations: bool = True
    zero_unauthorized_citations: bool = True
    all_spans_grounded: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "reason_code": self.reason_code,
            "step_count": len(self.steps),
            "steps": [s.to_dict() for s in self.steps],
            "rejections": [r.to_dict() for r in self.rejections],
            "zero_revoked_citations": self.zero_revoked_citations,
            "zero_unauthorized_citations": self.zero_unauthorized_citations,
            "all_spans_grounded": self.all_spans_grounded,
        }
