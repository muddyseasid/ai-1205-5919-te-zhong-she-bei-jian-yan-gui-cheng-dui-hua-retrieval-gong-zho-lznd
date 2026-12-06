"""M4: Hybrid sparse+dense pressure clause retrieval, stable softmax, and OOD rejection."""

from .clause_ranker import decimal_reference_softmax, stable_softmax
from .contracts import (
    ClauseRecord,
    RetrievalEvalMetrics,
    ScoredClauseHit,
    SearchResponse,
)
from .service import PressureClauseSearchService

__all__ = [
    "ClauseRecord",
    "PressureClauseSearchService",
    "RetrievalEvalMetrics",
    "ScoredClauseHit",
    "SearchResponse",
    "decimal_reference_softmax",
    "stable_softmax",
]
