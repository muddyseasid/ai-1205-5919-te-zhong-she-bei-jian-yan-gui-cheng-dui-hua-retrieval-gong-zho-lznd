"""Hybrid sparse BM25 + dense hashed-cosine ranker, stable softmax, and OOD free energy."""

from __future__ import annotations

import hashlib
import math
from collections import Counter
from decimal import Decimal, getcontext
from typing import Iterable, Sequence

from .contracts import RetrievalEvalMetrics


def stable_logsumexp(values: Sequence[float]) -> float:
    """Compute log(sum(exp(x))) safely via local maximum shifting."""
    if not values:
        return 0.0
    local_max = max(values)
    if math.isinf(local_max) and local_max < 0:
        return float("-inf")
    shifted_sum = sum(math.exp(v - local_max) for v in values)
    return local_max + math.log(shifted_sum)


def stable_softmax(logits: Sequence[float], temperature: float = 1.0) -> list[float]:
    """Compute numerically stable temperature-scaled Softmax."""
    if not logits:
        return []
    temp = max(float(temperature), 1e-6)
    scaled = [float(x) / temp for x in logits]
    local_max = max(scaled)
    exps = [math.exp(v - local_max) for v in scaled]
    denom = sum(exps)
    if denom <= 0.0 or math.isnan(denom) or math.isinf(denom):
        uniform = 1.0 / len(logits)
        return [uniform for _ in logits]
    return [e / denom for e in exps]


def decimal_reference_softmax(logits: Sequence[float], temperature: float = 1.0) -> list[float]:
    """High-precision Decimal reference Softmax used for numerical parity checks."""
    if not logits:
        return []
    getcontext().prec = 50
    temp = Decimal(str(max(float(temperature), 1e-6)))
    scaled = [Decimal(str(x)) / temp for x in logits]
    local_max = max(scaled)
    exps = [(v - local_max).exp() for v in scaled]
    denom = sum(exps)
    return [float(e / denom) for e in exps]


def compute_free_energy(logits: Sequence[float], temperature: float = 1.0) -> float:
    """Compute Helmholtz free energy E(x) = -T * LogSumExp(logits / T) for OOD detection."""
    if not logits:
        return 0.0
    temp = max(float(temperature), 1e-6)
    scaled = [float(x) / temp for x in logits]
    return -temp * stable_logsumexp(scaled)


def expected_calibration_error(
    confidences: Sequence[float],
    correctness: Sequence[int],
    num_bins: int = 10,
) -> float:
    """Compute Expected Calibration Error (ECE) over probability bins."""
    if not confidences or len(confidences) != len(correctness):
        return 0.0
    total = len(confidences)
    ece = 0.0
    for b in range(num_bins):
        low = b / num_bins
        high = (b + 1) / num_bins
        indices = [
            idx
            for idx, p in enumerate(confidences)
            if (low <= p < high) or (b == num_bins - 1 and p == 1.0)
        ]
        if not indices:
            continue
        avg_conf = sum(confidences[idx] for idx in indices) / len(indices)
        avg_acc = sum(correctness[idx] for idx in indices) / len(indices)
        ece += (len(indices) / total) * abs(avg_acc - avg_conf)
    return ece


def fit_temperature_scaler(
    logits_list: Sequence[Sequence[float]],
    labels: Sequence[int],
    candidates: Sequence[float] = (0.5, 0.75, 1.0, 1.15, 1.35, 1.6, 2.0, 2.5),
) -> float:
    """Select the temperature minimizing cross-entropy NLL on calibration samples."""
    if not logits_list or len(logits_list) != len(labels):
        return 1.0
    best_t = 1.0
    best_nll = float("inf")
    for temp in candidates:
        nll = 0.0
        for row, target_idx in zip(logits_list, labels):
            probs = stable_softmax(row, temperature=temp)
            p = max(probs[target_idx], 1e-12)
            nll -= math.log(p)
        if nll < best_nll:
            best_nll = nll
            best_t = temp
    return best_t


def dense_hashed_embedding(text: str, dim: int = 64) -> list[float]:
    """Build a deterministic L2-normalized signed feature-hashing vector over char n-grams."""
    vec = [0.0] * dim
    cleaned = "".join(ch.lower() for ch in text if not ch.isspace())
    if not cleaned:
        return vec
    grams: list[str] = []
    for n in (2, 3):
        if len(cleaned) < n:
            grams.append(cleaned)
        else:
            for idx in range(len(cleaned) - n + 1):
                grams.append(cleaned[idx : idx + n])
    for gram in grams:
        digest = hashlib.sha256(gram.encode("utf-8")).digest()
        bucket = int.from_bytes(digest[:4], "little") % dim
        sign = 1.0 if (digest[4] & 1) == 0 else -1.0
        vec[bucket] += sign
    norm = math.sqrt(sum(v * v for v in vec))
    if norm <= 1e-12:
        return vec
    return [v / norm for v in vec]


def cosine_similarity(vec_a: Sequence[float], vec_b: Sequence[float]) -> float:
    """Compute dot-product cosine similarity between pre-normalized vectors."""
    if not vec_a or len(vec_a) != len(vec_b):
        return 0.0
    return sum(a * b for a, b in zip(vec_a, vec_b))


def compute_bm25_scores(
    query_tokens: Sequence[str],
    doc_token_lists: Sequence[Sequence[str]],
    k1: float = 1.5,
    b: float = 0.75,
) -> tuple[list[float], list[tuple[str, ...]]]:
    """Compute BM25 scores and matched term lists across candidate documents."""
    n_docs = len(doc_token_lists)
    if n_docs == 0 or not query_tokens:
        return [0.0] * n_docs, [() for _ in range(n_docs)]

    doc_freqs: Counter[str] = Counter()
    doc_counters: list[Counter[str]] = []
    lengths: list[int] = []
    for tokens in doc_token_lists:
        cnt = Counter(tokens)
        doc_counters.append(cnt)
        lengths.append(len(tokens))
        for term in cnt:
            doc_freqs[term] += 1

    avgdl = sum(lengths) / max(n_docs, 1)
    avgdl = max(avgdl, 1.0)
    unique_q = list(dict.fromkeys(query_tokens))

    scores: list[float] = []
    matched_list: list[tuple[str, ...]] = []
    for cnt, dl in zip(doc_counters, lengths):
        score = 0.0
        matched: list[str] = []
        for term in unique_q:
            tf = cnt.get(term, 0)
            if tf <= 0:
                continue
            matched.append(term)
            df = doc_freqs.get(term, 0)
            idf = math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5))
            denom = tf + k1 * (1.0 - b + b * (dl / avgdl))
            score += idf * ((tf * (k1 + 1.0)) / max(denom, 1e-9))
        scores.append(score)
        matched_list.append(tuple(matched))
    return scores, matched_list


def evaluate_retrieval_metrics(
    ranked_ids_per_query: Sequence[Sequence[str]],
    relevant_sets_per_query: Sequence[Iterable[str]],
    k: int = 5,
) -> RetrievalEvalMetrics:
    """Evaluate NDCG@k, MRR, and Precision@k safely under empty positive sets."""
    if not ranked_ids_per_query or len(ranked_ids_per_query) != len(relevant_sets_per_query):
        return RetrievalEvalMetrics(
            ndcg_at_k=0.0,
            mrr=0.0,
            precision_at_k=0.0,
            empty_positive_buckets=len(ranked_ids_per_query) if ranked_ids_per_query else 1,
            evaluated_queries=len(ranked_ids_per_query),
        )

    ndcg_sum = 0.0
    mrr_sum = 0.0
    prec_sum = 0.0
    empty_buckets = 0
    non_empty_queries = 0

    for ranked, rel_iter in zip(ranked_ids_per_query, relevant_sets_per_query):
        rel = set(rel_iter)
        if not rel or not ranked:
            empty_buckets += 1
            continue
        non_empty_queries += 1
        top_k = list(ranked[:k])
        hits = [1.0 if cid in rel else 0.0 for cid in top_k]
        dcg = sum(h / math.log2(idx + 2) for idx, h in enumerate(hits))
        ideal_len = min(len(rel), k)
        idcg = sum(1.0 / math.log2(idx + 2) for idx in range(ideal_len))
        ndcg_sum += (dcg / idcg) if idcg > 0.0 else 0.0
        prec_sum += sum(hits) / max(len(top_k), 1)
        rr = 0.0
        for idx, cid in enumerate(top_k):
            if cid in rel:
                rr = 1.0 / (idx + 1)
                break
        mrr_sum += rr

    denom = max(non_empty_queries, 1)
    if non_empty_queries == 0:
        return RetrievalEvalMetrics(
            ndcg_at_k=0.0,
            mrr=0.0,
            precision_at_k=0.0,
            empty_positive_buckets=empty_buckets,
            evaluated_queries=len(ranked_ids_per_query),
        )
    return RetrievalEvalMetrics(
        ndcg_at_k=ndcg_sum / denom,
        mrr=mrr_sum / denom,
        precision_at_k=prec_sum / denom,
        empty_positive_buckets=empty_buckets,
        evaluated_queries=len(ranked_ids_per_query),
    )
