"""M4: Hybrid sparse+dense pressure clause retrieval, stable softmax, and OOD rejection."""

from .clause_ranker import (
    compute_bm25_scores,
    cosine_similarity,
    decimal_reference_softmax,
    dense_hashed_embedding,
    stable_softmax,
)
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
    "compute_bm25_scores",
    "cosine_similarity",
    "decimal_reference_softmax",
    "dense_hashed_embedding",
    "stable_softmax",
]
