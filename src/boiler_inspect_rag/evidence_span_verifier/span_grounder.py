"""Sentence-level span grounding and pressure-ratio computation for inspection checklists."""

from __future__ import annotations

import re
from decimal import Decimal

from boiler_inspect_rag.pressure_clause_search import ClauseRecord, ScoredClauseHit
from boiler_inspect_rag.vessel_turn_resolver import TurnResolutionResult

_SENTENCE_SPLIT_RE = re.compile(r"[^。；;]+[。；;]?")


def extract_best_evidence_span(
    clause: ClauseRecord,
    query_tokens: tuple[str, ...],
) -> tuple[str, int, int, int, int]:
    """Select the most relevant sentence span in clause.text and compute exact char/byte bounds."""
    text = clause.text
    if not text:
        return "", 0, 0, 0, 0

    candidates: list[tuple[int, int, str]] = []
    for match in _SENTENCE_SPLIT_RE.finditer(text):
        seg = match.group(0).strip()
        if seg:
            start = text.find(seg, match.start())
            end = start + len(seg)
            candidates.append((start, end, seg))

    if not candidates:
        candidates = [(0, len(text), text)]

    best_score = -1
    best = candidates[0]
    for start, end, seg in candidates:
        lowered = seg.lower()
        score = sum(1 for tok in query_tokens if tok in lowered)
        if score > best_score:
            best_score = score
            best = (start, end, seg)

    char_start, char_end, quote = best
    byte_start = len(text[:char_start].encode("utf-8"))
    byte_end = byte_start + len(quote.encode("utf-8"))
    return quote, char_start, char_end, byte_start, byte_end


def verify_exact_span(
    clause_text: str,
    quote: str,
    span_start: int,
    span_end: int,
    byte_start: int,
    byte_end: int,
) -> bool:
    """Verify both character and UTF-8 byte offsets match the exact clause substring."""
    if span_start < 0 or span_end > len(clause_text) or span_start >= span_end:
        return False
    if clause_text[span_start:span_end] != quote:
        return False
    raw_bytes = clause_text.encode("utf-8")
    if byte_start < 0 or byte_end > len(raw_bytes) or byte_start >= byte_end:
        return False
    try:
        decoded = raw_bytes[byte_start:byte_end].decode("utf-8")
    except UnicodeDecodeError:
        return False
    return decoded == quote


def compute_pressure_guidance(
    clause: ClauseRecord,
    turn_result: TurnResolutionResult,
) -> str:
    """Derive concrete test-pressure note from resolved equipment pressure and clause range."""
    p = turn_result.equipment_state.pressure_mpa
    if p is None:
        return f"适用压力区间 {clause.pressure_min_mpa}–{clause.pressure_max_mpa} MPa（未提供实测工作压力）"

    p_dec = Decimal(str(p))
    if clause.clause_id.startswith("TSG11-9.2"):
        factor = Decimal("1.25") if p_dec >= Decimal("3.8") else Decimal("1.5")
        test_p = max(p_dec * factor, Decimal("0.2")).quantize(Decimal("0.01"))
        return f"依据工作压力 {p} MPa（系数 {factor}x），建议水压试验压力 {test_p} MPa"
    if clause.clause_id.startswith("TSG21-") and "8.3.2" in clause.clause_id:
        test_p = (p_dec * Decimal("1.25")).quantize(Decimal("0.01"))
        return f"依据设计压力 {p} MPa（1.25x），基础液压试验压力 {test_p} MPa（需乘温度许用应力比）"
    if clause.clause_id.startswith("TSGZF001-4.3"):
        set_min = (p_dec * Decimal("1.05")).quantize(Decimal("0.01"))
        seal_p = (set_min * Decimal("0.90")).quantize(Decimal("0.01"))
        return f"工作压力 {p} MPa 下整定压力下限 {set_min} MPa，对应密封试验参考 {seal_p} MPa"
    return f"设备压力 {p} MPa 处于条文核定范围 [{clause.pressure_min_mpa}, {clause.pressure_max_mpa}] MPa"


def build_candidate_step(
    step_no: int,
    hit: ScoredClauseHit,
    turn_result: TurnResolutionResult,
) -> tuple[str, int, int, int, int, str]:
    """Extract evidence span and pressure guidance for a single ranked clause hit."""
    quote, c_start, c_end, b_start, b_end = extract_best_evidence_span(
        hit.clause, turn_result.query_tokens
    )
    note = compute_pressure_guidance(hit.clause, turn_result)
    return quote, c_start, c_end, b_start, b_end, note
