"""Immutable version-bound search view with keyword BM25 and semantic hashed cosine indexes.

A ``VersionedSearchView`` is built *offline* from one ``ReleaseSnapshot`` and contains
both indexes over exactly the same clause set and generation. The service swaps the
active view reference in a single assignment, so every keyword and semantic query after
a successful publish observes the new version together and no query can mix old and new
clause texts of the same regulation family.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from boiler_inspect_rag.pressure_clause_search import (
    compute_bm25_scores,
    cosine_similarity,
    dense_hashed_embedding,
)

from .contracts import (
    DEFAULT_DENSE_DIM,
    ReleaseClause,
    ReleaseSearchHit,
    ReleaseSnapshot,
)

# Domain keywords shared by the keyword surface (extends M4's boiler/vessel lexicon
# with the liquid-ammonia tank revision vocabulary).
KEYWORD_LEXICON: tuple[str, ...] = (
    # ammonia tank domain
    "液氨", "液氨储罐", "氨", "氨气", "氨介质", "储罐", "充装系数", "充装量", "防超装",
    "紧急切断", "紧急切断阀", "切断阀", "故障安全", "失气", "失电", "联锁", "液位",
    "高液位报警", "液位计", "压力表", "温度计", "安全阀", "全启式", "先导式", "铅封",
    "排放管", "根部截止阀", "饱和蒸汽压力", "设计压力", "工作压力", "最高工作压力",
    # inspection actions / methods
    "耐压试验", "液压试验", "气压试验", "气密性试验", "试验压力", "压力系数", "1.25",
    "1.30", "1.10", "保压", "保压时间", "压降", "密封点", "渗漏", "泄漏", "检漏",
    "肥皂水", "氦质谱", "氨气检测报警仪", "焊缝", "焊接接头", "a、b类", "无损检测",
    "磁粉", "渗透", "mt", "pt", "射线检测", "应力腐蚀", "热影响区", "裂纹", "测厚",
    "定点测厚", "腐蚀", "剩余壁厚", "强度校核", "罐壁", "封头", "接管", "法兰", "阀门",
    "定期检验", "全面检验", "外部检验", "内部检验", "动作试验", "远程", "响应时间",
    "关闭时间", "干燥洁净空气", "氮气", "试验介质", "许用应力", "温度修正",
    # regulation ids / generic
    "tsg", "tsg-nh3", "nh3", "2019", "2026", "局部修订", "修改单", "现行", "废止",
    "规程", "条文", "检验", "核查", "复核", "合格",
)


def tokenize_release_text(*parts: str) -> tuple[str, ...]:
    """Tokenize release text with domain keywords plus CJK bigrams (mirrors M4 style)."""
    combined = " ".join(str(p or "") for p in parts)
    lowered = combined.lower()
    tokens: list[str] = []
    for kw in KEYWORD_LEXICON:
        if kw in lowered:
            tokens.append(kw)
    cjk_seq = "".join(ch for ch in combined if "一" <= ch <= "鿿")
    for idx in range(max(0, len(cjk_seq) - 1)):
        tokens.append(cjk_seq[idx : idx + 2])
    return tuple(tokens)


def _clause_document_text(clause: ReleaseClause) -> str:
    return " ".join(
        [
            clause.clause_id,
            clause.standard_id,
            clause.family,
            clause.section_code,
            clause.inspection_action,
            clause.acceptance_metric,
            clause.text,
        ]
    )


@dataclass(frozen=True)
class RankedClause:
    clause: ReleaseClause
    keyword_score: float
    semantic_score: float
    matched_terms: tuple[str, ...]
    blend: float = 0.0


class VersionedSearchView:
    """One immutable generation's dual index; all searches are bound to its snapshot."""

    def __init__(self, snapshot: ReleaseSnapshot, dense_dim: int = DEFAULT_DENSE_DIM) -> None:
        self.snapshot = snapshot
        self.dense_dim = dense_dim
        self.generation = snapshot.generation
        self.config_hash = snapshot.config_hash
        self.release_id = snapshot.release_id
        self._clauses: dict[str, ReleaseClause] = {c.clause_id: c for c in snapshot.clauses}
        self._tokens: dict[str, tuple[str, ...]] = {
            c.clause_id: tokenize_release_text(_clause_document_text(c)) for c in snapshot.clauses
        }
        self._vecs: dict[str, list[float]] = {
            c.clause_id: dense_hashed_embedding(
                f"{c.inspection_action} {c.acceptance_metric} {c.text}", dim=dense_dim
            )
            for c in snapshot.clauses
        }

    @property
    def clause_count(self) -> int:
        return len(self._clauses)

    def get(self, clause_id: str) -> ReleaseClause | None:
        return self._clauses.get(clause_id)

    def clause_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._clauses))

    def _filtered_ids(self, family: str | None, standard_id: str | None) -> list[str]:
        ids: list[str] = []
        for cid, clause in self._clauses.items():
            if family is not None and clause.family != family and not clause.standard_id.startswith(
                f"{family}-"
            ):
                continue
            if standard_id is not None and clause.standard_id != standard_id:
                continue
            ids.append(cid)
        return sorted(ids)

    def rank_keyword(
        self,
        query: str,
        family: str | None = None,
        standard_id: str | None = None,
        top_k: int = 5,
    ) -> list[RankedClause]:
        ids = self._filtered_ids(family, standard_id)
        if not ids:
            return []
        q_tokens = tokenize_release_text(query)
        doc_tokens = [self._tokens[cid] for cid in ids]
        bm25_scores, matched = compute_bm25_scores(q_tokens, doc_tokens)
        ranked = [
            RankedClause(self._clauses[cid], float(bm25_scores[idx]), 0.0, matched[idx])
            for idx, cid in enumerate(ids)
            if bm25_scores[idx] > 0.0
        ]
        ranked.sort(key=lambda r: (-r.keyword_score, r.clause.clause_id))
        return ranked[: max(1, top_k)]

    def rank_semantic(
        self,
        query: str,
        family: str | None = None,
        standard_id: str | None = None,
        top_k: int = 5,
    ) -> list[RankedClause]:
        ids = self._filtered_ids(family, standard_id)
        if not ids:
            return []
        q_vec = dense_hashed_embedding(query, dim=self.dense_dim)
        ranked: list[RankedClause] = []
        for cid in ids:
            cos = cosine_similarity(q_vec, self._vecs[cid])
            if cos > 0.0:
                ranked.append(RankedClause(self._clauses[cid], 0.0, float(cos), ()))
        ranked.sort(key=lambda r: (-r.semantic_score, r.clause.clause_id))
        return ranked[: max(1, top_k)]

    def rank_hybrid(
        self,
        query: str,
        family: str | None = None,
        standard_id: str | None = None,
        top_k: int = 5,
        sparse_weight: float = 0.62,
        dense_weight: float = 0.38,
    ) -> list[RankedClause]:
        ids = self._filtered_ids(family, standard_id)
        if not ids:
            return []
        q_tokens = tokenize_release_text(query)
        doc_tokens = [self._tokens[cid] for cid in ids]
        bm25_scores, matched = compute_bm25_scores(q_tokens, doc_tokens)
        q_vec = dense_hashed_embedding(query, dim=self.dense_dim)
        cos_scores = [cosine_similarity(q_vec, self._vecs[cid]) for cid in ids]
        max_bm25 = max(bm25_scores) if bm25_scores else 0.0
        ranked: list[RankedClause] = []
        for idx, cid in enumerate(ids):
            norm_bm25 = (bm25_scores[idx] / max_bm25) if max_bm25 > 1e-9 else 0.0
            blend = sparse_weight * norm_bm25 + dense_weight * max(cos_scores[idx], 0.0)
            ranked.append(
                RankedClause(
                    clause=self._clauses[cid],
                    keyword_score=float(bm25_scores[idx]),
                    semantic_score=float(cos_scores[idx]),
                    matched_terms=matched[idx],
                    blend=float(blend),
                )
            )
        ranked.sort(key=lambda r: (-r.blend, r.clause.clause_id))
        return ranked[: max(1, top_k)]

    def to_hits(
        self,
        ranked: Sequence[RankedClause],
        mode: str,
    ) -> list[ReleaseSearchHit]:
        hits: list[ReleaseSearchHit] = []
        for rank_idx, item in enumerate(ranked, start=1):
            if mode == "keyword":
                score = item.keyword_score
            elif mode == "semantic":
                score = item.semantic_score
            else:
                score = item.blend
            hits.append(
                ReleaseSearchHit(
                    clause=item.clause,
                    rank=rank_idx,
                    score=float(score),
                    keyword_score=item.keyword_score,
                    semantic_score=item.semantic_score,
                    matched_terms=item.matched_terms,
                    mode=mode,
                    generation=self.generation,
                    config_hash=self.config_hash,
                    release_id=self.release_id,
                )
            )
        return hits
