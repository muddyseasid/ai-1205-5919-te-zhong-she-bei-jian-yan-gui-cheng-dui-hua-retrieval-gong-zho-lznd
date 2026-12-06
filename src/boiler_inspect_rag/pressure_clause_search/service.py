"""Service facade for M4 hybrid clause ranking, OOD rejection, and epoch invalidation."""

from __future__ import annotations

from typing import Any, Iterable, Mapping, Sequence

from boiler_inspect_rag.core import load_defaults_config, load_sample_corpus
from boiler_inspect_rag.standard_supersede_dag import StandardSupersedeDagService
from boiler_inspect_rag.trade_role_acl_gate import AclGateDecision, ClauseSecurityMeta
from boiler_inspect_rag.vessel_turn_resolver import TurnResolutionResult

from .clause_ranker import (
    compute_bm25_scores,
    compute_free_energy,
    cosine_similarity,
    dense_hashed_embedding,
    evaluate_retrieval_metrics,
    stable_softmax,
)
from .contracts import ClauseRecord, RetrievalEvalMetrics, ScoredClauseHit, SearchResponse


class PressureClauseSearchService:
    """Rank authorized active pressure clauses with hybrid scoring and epoch-bound caching."""

    def __init__(
        self,
        clauses: Iterable[ClauseRecord | Mapping[str, Any]] | None = None,
        supersede_service: StandardSupersedeDagService | None = None,
        ranking_config: Mapping[str, Any] | None = None,
    ) -> None:
        raw_clauses = load_sample_corpus().get("clauses", []) if clauses is None else list(clauses)
        cfg = dict(ranking_config) if ranking_config is not None else dict(load_defaults_config().get("ranking", {}))
        self._sparse_weight = float(cfg.get("sparse_weight", 0.62))
        self._dense_weight = float(cfg.get("dense_weight", 0.38))
        self._temperature = float(cfg.get("softmax_temperature", 1.15))
        self._ood_energy_threshold = float(cfg.get("ood_energy_threshold", -1.2))
        self._ood_min_cosine = float(cfg.get("ood_min_cosine", 0.14))
        self._default_top_k = int(cfg.get("top_k", 5))
        self._dense_dim = int(cfg.get("dense_dim", 64))

        self._supersede_service = supersede_service or StandardSupersedeDagService()
        self._clauses: dict[str, ClauseRecord] = {}
        self._clause_tokens: dict[str, tuple[str, ...]] = {}
        self._clause_vecs: dict[str, list[float]] = {}
        self._epoch_config_hash: str = self._supersede_service.epoch_config_hash
        self._epoch_revision: int = self._supersede_service.epoch_revision
        self._query_cache: dict[tuple[str, str, str, tuple[str, ...], str | None], SearchResponse] = {}
        self._index_clauses(raw_clauses)

    def _coerce_clause(self, item: ClauseRecord | Mapping[str, Any]) -> ClauseRecord:
        if isinstance(item, ClauseRecord):
            return item
        return ClauseRecord(
            clause_id=str(item["clause_id"]),
            standard_id=str(item["standard_id"]),
            section_code=str(item.get("section_code", "")),
            equipment_types=tuple(str(x) for x in item.get("equipment_types", ())),
            allowed_trades=tuple(str(x) for x in item.get("allowed_trades", ())),
            security_tier=str(item.get("security_tier", "INTERNAL_TECH")),
            pressure_min_mpa=float(item.get("pressure_min_mpa", 0.0)),
            pressure_max_mpa=float(item.get("pressure_max_mpa", 100.0)),
            inspection_action=str(item.get("inspection_action", "")),
            acceptance_metric=str(item.get("acceptance_metric", "")),
            text=str(item["text"]),
        )

    def _tokenize_clause(self, clause: ClauseRecord) -> tuple[str, ...]:
        combined = " ".join([
            clause.clause_id,
            clause.standard_id,
            clause.inspection_action,
            clause.acceptance_metric,
            clause.text,
        ])
        lowered = combined.lower()
        tokens: list[str] = []
        keywords = (
            "水压试验", "耐压试验", "液压试验", "气压试验", "整定压力", "密封试验", "回座压力",
            "锅炉", "锅筒", "压力容器", "液氨", "安全阀", "射线检测", "无损检测", "底片黑度",
            "透照厚度比", "像质计", "焊缝", "咬边", "测厚", "铅封", "保压", "设计压力", "工作压力",
            "饱和蒸汽", "湿硫化氢", "应力腐蚀", "tsg", "nb/t", "47013", "zf001", "mpa", "1.25", "1.5",
        )
        for kw in keywords:
            if kw in lowered:
                tokens.append(kw)
        # Add Chinese bigrams from clause text & action
        cjk_seq = "".join(ch for ch in combined if "\u4e00" <= ch <= "\u9fff")
        for idx in range(max(0, len(cjk_seq) - 1)):
            tokens.append(cjk_seq[idx : idx + 2])
        return tuple(tokens)

    def _index_clauses(self, raw_clauses: Sequence[ClauseRecord | Mapping[str, Any]]) -> None:
        self._clauses.clear()
        self._clause_tokens.clear()
        self._clause_vecs.clear()
        for raw in raw_clauses:
            clause = self._coerce_clause(raw)
            self._clauses[clause.clause_id] = clause
            self._clause_tokens[clause.clause_id] = self._tokenize_clause(clause)
            full_text = f"{clause.inspection_action} {clause.acceptance_metric} {clause.text}"
            self._clause_vecs[clause.clause_id] = dense_hashed_embedding(full_text, dim=self._dense_dim)

    @property
    def epoch_config_hash(self) -> str:
        return self._epoch_config_hash

    @property
    def cache_size(self) -> int:
        return len(self._query_cache)

    def sync_epoch_hash(self, new_config_hash: str, new_revision: int) -> None:
        """Invalidate retrieval query cache whenever M6 broadcasts a new epoch config_hash."""
        if new_config_hash != self._epoch_config_hash:
            self._query_cache.clear()
        self._epoch_config_hash = new_config_hash
        self._epoch_revision = new_revision

    def export_security_metadata(self) -> list[ClauseSecurityMeta]:
        """Expose clause security metadata for M2 pre-retrieval ACL gating."""
        return [
            ClauseSecurityMeta(
                clause_id=c.clause_id,
                standard_id=c.standard_id,
                allowed_trades=c.allowed_trades,
                security_tier=c.security_tier,
                equipment_types=c.equipment_types,
            )
            for c in self._clauses.values()
        ]

    def get_clause(self, clause_id: str) -> ClauseRecord | None:
        return self._clauses.get(clause_id)

    def list_clauses(self) -> tuple[ClauseRecord, ...]:
        """Return all currently indexed clause records in stable clause_id order."""
        return tuple(self._clauses[cid] for cid in sorted(self._clauses))

    def replace_corpus(
        self,
        clauses: Iterable[ClauseRecord | Mapping[str, Any]],
        config_hash: str | None = None,
        revision: int | None = None,
        reason: str = "CORPUS_SWITCH",
    ) -> int:
        """Atomically rebuild keyword tokens and dense vectors from a new clause snapshot.

        Both the BM25 keyword index and the hashed semantic index are rebuilt together
        from the supplied immutable snapshot before the service swaps its corpus maps,
        so a running process switches every search surface to one new generation without
        a restart and never serves a mixture of old/new clause texts. Query caches are
        invalidated. Returns the number of indexed clauses.
        """
        raw = list(clauses)
        new_clauses: dict[str, ClauseRecord] = {}
        new_tokens: dict[str, tuple[str, ...]] = {}
        new_vecs: dict[str, list[float]] = {}
        for raw_clause in raw:
            clause = self._coerce_clause(raw_clause)
            new_clauses[clause.clause_id] = clause
            new_tokens[clause.clause_id] = self._tokenize_clause(clause)
            full_text = f"{clause.inspection_action} {clause.acceptance_metric} {clause.text}"
            new_vecs[clause.clause_id] = dense_hashed_embedding(full_text, dim=self._dense_dim)

        # Build-offline then swap references: readers always observe one complete index.
        self._clauses = new_clauses
        self._clause_tokens = new_tokens
        self._clause_vecs = new_vecs
        self._query_cache.clear()
        if config_hash is not None:
            self._epoch_config_hash = str(config_hash)
        if revision is not None:
            self._epoch_revision = int(revision)
        self._last_corpus_switch = {"reason": reason, "clause_count": len(new_clauses)}
        return len(new_clauses)

    @property
    def last_corpus_switch(self) -> dict[str, Any]:
        """Metadata about the most recent in-place corpus generation switch."""
        return dict(getattr(self, "_last_corpus_switch", {"reason": "INITIAL_INDEX", "clause_count": len(self._clauses)}))

    def search(
        self,
        turn_result: TurnResolutionResult,
        acl_decision: AclGateDecision,
        as_of_date: str = "2026-12-01",
        top_k: int | None = None,
    ) -> SearchResponse:
        """Execute epoch-aware, ACL-filtered hybrid search with OOD free-energy gating."""
        # Ensure we align with M3's latest epoch hash if updated
        if self._supersede_service.epoch_config_hash != self._epoch_config_hash:
            self.sync_epoch_hash(
                self._supersede_service.epoch_config_hash,
                self._supersede_service.epoch_revision,
            )

        k = top_k if top_k is not None else self._default_top_k
        eq_type = turn_result.equipment_state.equipment_type
        cache_key = (
            self._epoch_config_hash,
            turn_result.rewritten_query,
            as_of_date,
            tuple(sorted(acl_decision.authorized_clause_ids)),
            eq_type,
        )
        cached = self._query_cache.get(cache_key)
        if cached is not None:
            return SearchResponse(
                status=cached.status,
                reason_code=cached.reason_code,
                epoch_config_hash=cached.epoch_config_hash,
                epoch_revision=cached.epoch_revision,
                free_energy=cached.free_energy,
                is_ood_rejected=cached.is_ood_rejected,
                hits=cached.hits,
                filtered_out_revoked=cached.filtered_out_revoked,
                cache_hit=True,
            )

        # Filter authorized clauses against active standards in M3
        candidates: list[ClauseRecord] = []
        filtered_revoked: list[str] = []
        for cid in acl_decision.authorized_clause_ids:
            clause = self._clauses.get(cid)
            if clause is None:
                continue
            resolution = self._supersede_service.resolve_standard(clause.standard_id, as_of_date=as_of_date)
            if not resolution.is_active:
                filtered_revoked.append(cid)
                continue
            candidates.append(clause)

        # Empty authorized/active corpus guard (zero-division safe)
        if not candidates:
            resp = SearchResponse(
                status="EMPTY_AUTHORIZED_CORPUS",
                reason_code="NO_AUTHORIZED_ACTIVE_CLAUSES",
                epoch_config_hash=self._epoch_config_hash,
                epoch_revision=self._epoch_revision,
                free_energy=0.0,
                is_ood_rejected=False,
                hits=(),
                filtered_out_revoked=tuple(filtered_revoked),
                cache_hit=False,
            )
            self._query_cache[cache_key] = resp
            return resp

        doc_tokens = [self._clause_tokens[c.clause_id] for c in candidates]
        bm25_scores, matched_terms = compute_bm25_scores(turn_result.query_tokens, doc_tokens)
        query_vec = dense_hashed_embedding(turn_result.rewritten_query, dim=self._dense_dim)
        dense_scores = [cosine_similarity(query_vec, self._clause_vecs[c.clause_id]) for c in candidates]

        max_bm25 = max(bm25_scores) if bm25_scores else 0.0
        logits: list[float] = []
        for clause, bm25, cos_sim in zip(candidates, bm25_scores, dense_scores):
            norm_bm25 = (bm25 / max_bm25) if max_bm25 > 1e-9 else 0.0
            eq_bonus = 0.75 if (eq_type and eq_type in clause.equipment_types) else 0.0
            pressure = turn_result.equipment_state.pressure_mpa
            p_bonus = 0.0
            if pressure is not None and clause.pressure_min_mpa <= pressure <= clause.pressure_max_mpa:
                p_bonus = 0.35
            # Baseline offset -2.0 separates OOD (logits < 0) from in-domain matches (logits > 2)
            logit = (
                6.0 * self._sparse_weight * norm_bm25
                + 5.0 * self._dense_weight * max(cos_sim, 0.0)
                + 0.45 * bm25
                + eq_bonus
                + p_bonus
                - 2.0
            )
            logits.append(logit)

        free_energy = compute_free_energy(logits, temperature=self._temperature)
        max_cos = max(dense_scores) if dense_scores else 0.0
        is_ood = (free_energy > self._ood_energy_threshold) and (
            max_bm25 < 0.8 or max_cos < self._ood_min_cosine
        )

        if is_ood:
            resp = SearchResponse(
                status="OOD_REJECTED",
                reason_code="ERR_OOD_QUERY_REJECTED",
                epoch_config_hash=self._epoch_config_hash,
                epoch_revision=self._epoch_revision,
                free_energy=free_energy,
                is_ood_rejected=True,
                hits=(),
                filtered_out_revoked=tuple(filtered_revoked),
                cache_hit=False,
            )
            self._query_cache[cache_key] = resp
            return resp

        probs = stable_softmax(logits, temperature=self._temperature)
        order = sorted(range(len(candidates)), key=lambda idx: (-logits[idx], candidates[idx].clause_id))
        hits: list[ScoredClauseHit] = []
        for rank_idx, cand_idx in enumerate(order[:k], start=1):
            hits.append(
                ScoredClauseHit(
                    clause=candidates[cand_idx],
                    rank=rank_idx,
                    sparse_bm25=bm25_scores[cand_idx],
                    dense_cosine=dense_scores[cand_idx],
                    raw_logit=logits[cand_idx],
                    calibrated_prob=probs[cand_idx],
                    matched_terms=matched_terms[cand_idx],
                )
            )

        resp = SearchResponse(
            status="OK",
            reason_code="RETRIEVAL_OK",
            epoch_config_hash=self._epoch_config_hash,
            epoch_revision=self._epoch_revision,
            free_energy=free_energy,
            is_ood_rejected=False,
            hits=tuple(hits),
            filtered_out_revoked=tuple(filtered_revoked),
            cache_hit=False,
        )
        self._query_cache[cache_key] = resp
        return resp

    def evaluate_batch(
        self,
        ranked_ids_per_query: Sequence[Sequence[str]],
        relevant_sets_per_query: Sequence[Iterable[str]],
        k: int = 5,
    ) -> RetrievalEvalMetrics:
        """Expose empty-bucket-safe retrieval evaluation metrics."""
        return evaluate_retrieval_metrics(ranked_ids_per_query, relevant_sets_per_query, k=k)
