"""Service facade for M1 multi-turn equipment coreference and offset alignment."""

from __future__ import annotations

from typing import Sequence

from .contracts import (
    DialogueTurn,
    ResolvedEquipmentState,
    SpanAnchor,
    TurnResolutionResult,
)
from .turn_lexer import (
    build_aligned_normalization,
    extract_turn_anchors,
    tokenize_boiler_terms,
)

_EQUIPMENT_TYPE_ZH: dict[str, str] = {
    "boiler": "锅炉",
    "steam_drum": "锅筒",
    "pressure_vessel": "压力容器",
    "heat_exchanger": "换热器",
    "safety_valve": "安全阀",
    "weld_seam": "承压焊缝",
}


class VesselTurnResolverService:
    """Resolve equipment coreferences across turns while preserving exact raw char/byte spans."""

    def resolve_turns(
        self,
        current_query: str,
        history: Sequence[DialogueTurn | str] = (),
    ) -> TurnResolutionResult:
        """Merge prior dialogue context into current query and verify every span anchor."""
        eq_type: str | None = None
        eq_tag: str | None = None
        pressure_mpa: float | None = None
        medium: str | None = None
        std_hints: list[str] = []
        resolved_from_turn: int | None = None

        for idx, item in enumerate(history):
            utterance = item.utterance if isinstance(item, DialogueTurn) else str(item)
            turn_no = item.turn_index if isinstance(item, DialogueTurn) else idx
            aligned_hist = build_aligned_normalization(utterance)
            _, info = extract_turn_anchors(aligned_hist)
            if info["equipment_type"] is not None:
                eq_type = str(info["equipment_type"])
                resolved_from_turn = turn_no
            if info["equipment_tag"] is not None:
                eq_tag = str(info["equipment_tag"])
                resolved_from_turn = turn_no
            if info["pressure_mpa"] is not None:
                pressure_mpa = float(info["pressure_mpa"])  # type: ignore[arg-type]
                resolved_from_turn = turn_no
            if info["medium"] is not None:
                medium = str(info["medium"])
                resolved_from_turn = turn_no
            for hint in info["standard_hints"]:  # type: ignore[attr-defined]
                if hint not in std_hints:
                    std_hints.append(hint)

        aligned_cur = build_aligned_normalization(current_query)
        cur_anchors, cur_info = extract_turn_anchors(aligned_cur)
        anaphora_resolved = False

        if cur_info["equipment_type"] is not None:
            eq_type = str(cur_info["equipment_type"])
        elif eq_type is not None and (cur_info["has_anaphora"] or len(history) > 0):
            anaphora_resolved = True

        if cur_info["equipment_tag"] is not None:
            eq_tag = str(cur_info["equipment_tag"])
        elif eq_tag is not None and cur_info["has_anaphora"]:
            anaphora_resolved = True

        if cur_info["pressure_mpa"] is not None:
            pressure_mpa = float(cur_info["pressure_mpa"])  # type: ignore[arg-type]
        elif pressure_mpa is not None and cur_info["has_anaphora"]:
            anaphora_resolved = True

        if cur_info["medium"] is not None:
            medium = str(cur_info["medium"])
        elif medium is not None and cur_info["has_anaphora"]:
            anaphora_resolved = True

        for hint in cur_info["standard_hints"]:  # type: ignore[attr-defined]
            if hint not in std_hints:
                std_hints.append(hint)

        state = ResolvedEquipmentState(
            equipment_type=eq_type,
            equipment_tag=eq_tag,
            pressure_mpa=pressure_mpa,
            medium=medium,
            standard_hints=tuple(std_hints),
            anaphora_resolved=anaphora_resolved,
            resolved_from_turn=resolved_from_turn if anaphora_resolved else None,
        )

        context_prefixes: list[str] = []
        if eq_type and eq_type not in str(cur_info["equipment_type"]):
            context_prefixes.append(_EQUIPMENT_TYPE_ZH.get(eq_type, eq_type))
        if eq_tag and eq_tag not in aligned_cur.norm_text.upper():
            context_prefixes.append(eq_tag)
        if pressure_mpa is not None and cur_info["pressure_mpa"] is None:
            context_prefixes.append(f"{pressure_mpa}MPa")
        if medium and cur_info["medium"] is None:
            context_prefixes.append(medium)

        rewritten = (
            f"[{' '.join(context_prefixes)}] {aligned_cur.norm_text}"
            if context_prefixes
            else aligned_cur.norm_text
        )

        verified = all(anchor.verify_against(current_query) for anchor in cur_anchors)
        tokens = tokenize_boiler_terms(rewritten)

        return TurnResolutionResult(
            raw_query=current_query,
            normalized_query=aligned_cur.norm_text,
            rewritten_query=rewritten,
            equipment_state=state,
            anchors=tuple(cur_anchors),
            query_tokens=tokens,
            alignment_verified=verified,
        )

    def verify_anchors(self, raw_text: str, anchors: Sequence[SpanAnchor]) -> bool:
        """Validate every anchor against raw string character and UTF-8 byte offsets."""
        return all(anchor.verify_against(raw_text) for anchor in anchors)
