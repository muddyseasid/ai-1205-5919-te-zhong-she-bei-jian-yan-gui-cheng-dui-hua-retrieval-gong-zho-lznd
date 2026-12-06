"""Data contracts for M4 pressure equipment clause retrieval and calibration."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class ClauseRecord:
    """Single special equipment regulation clause in the searchable corpus."""

    clause_id: str
    standard_id: str
    section_code: str
    equipment_types: tuple[str, ...]
    allowed_trades: tuple[str, ...]
    security_tier: str
    pressure_min_mpa: float
    pressure_max_mpa: float
    inspection_action: str
    acceptance_metric: str
    text: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "clause_id": self.clause_id,
            "standard_id": self.standard_id,
            "section_code": self.section_code,
            "equipment_types": list(self.equipment_types),
            "allowed_trades": list(self.allowed_trades),
            "security_tier": self.security_tier,
            "pressure_min_mpa": self.pressure_min_mpa,
            "pressure_max_mpa": self.pressure_max_mpa,
            "inspection_action": self.inspection_action,
            "acceptance_metric": self.acceptance_metric,
            "text": self.text,
        }


@dataclass(frozen=True)
class ScoredClauseHit:
    """Ranked clause hit with sparse, dense, logit, and calibrated probability scores."""

    clause: ClauseRecord
    rank: int
    sparse_bm25: float
    dense_cosine: float
    raw_logit: float
    calibrated_prob: float
    matched_terms: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "clause_id": self.clause.clause_id,
            "standard_id": self.clause.standard_id,
            "section_code": self.clause.section_code,
            "rank": self.rank,
            "sparse_bm25": round(self.sparse_bm25, 6),
            "dense_cosine": round(self.dense_cosine, 6),
            "raw_logit": round(self.raw_logit, 6),
            "calibrated_prob": round(self.calibrated_prob, 6),
            "matched_terms": list(self.matched_terms),
        }


@dataclass(frozen=True)
class RetrievalEvalMetrics:
    """Offline/runtime retrieval quality metrics with explicit empty-bucket handling."""

    ndcg_at_k: float
    mrr: float
    precision_at_k: float
    empty_positive_buckets: int
    evaluated_queries: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "ndcg_at_k": round(self.ndcg_at_k, 6),
            "mrr": round(self.mrr, 6),
            "precision_at_k": round(self.precision_at_k, 6),
            "empty_positive_buckets": self.empty_positive_buckets,
            "evaluated_queries": self.evaluated_queries,
        }


@dataclass(frozen=True)
class SearchResponse:
    """Result returned by M4 pressure clause search including OOD & epoch metadata."""

    status: str  # OK, EMPTY_AUTHORIZED_CORPUS, OOD_REJECTED
    reason_code: str
    epoch_config_hash: str
    epoch_revision: int
    free_energy: float
    is_ood_rejected: bool
    hits: tuple[ScoredClauseHit, ...] = field(default_factory=tuple)
    filtered_out_revoked: tuple[str, ...] = field(default_factory=tuple)
    cache_hit: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "reason_code": self.reason_code,
            "epoch_config_hash": self.epoch_config_hash,
            "epoch_revision": self.epoch_revision,
            "free_energy": round(self.free_energy, 6),
            "is_ood_rejected": self.is_ood_rejected,
            "hits": [h.to_dict() for h in self.hits],
            "filtered_out_revoked": list(self.filtered_out_revoked),
            "cache_hit": self.cache_hit,
        }
