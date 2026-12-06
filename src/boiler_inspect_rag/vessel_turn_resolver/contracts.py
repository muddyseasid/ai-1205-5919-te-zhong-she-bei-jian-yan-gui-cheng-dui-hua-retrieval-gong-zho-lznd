"""Data contracts for multi-turn special equipment coreference and offset alignment."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class SpanAnchor:
    """Character and UTF-8 byte offset anchor referencing the exact raw input string."""

    surface: str
    normalized: str
    entity_kind: str
    char_start: int
    char_end: int
    byte_start: int
    byte_end: int

    def verify_against(self, raw_text: str) -> bool:
        """Verify that both character and UTF-8 byte slices match surface verbatim."""
        if self.char_start < 0 or self.char_end > len(raw_text) or self.char_start > self.char_end:
            return False
        if raw_text[self.char_start : self.char_end] != self.surface:
            return False
        raw_bytes = raw_text.encode("utf-8")
        if self.byte_start < 0 or self.byte_end > len(raw_bytes) or self.byte_start > self.byte_end:
            return False
        try:
            decoded = raw_bytes[self.byte_start : self.byte_end].decode("utf-8")
        except UnicodeDecodeError:
            return False
        return decoded == self.surface

    def to_dict(self) -> dict[str, Any]:
        return {
            "surface": self.surface,
            "normalized": self.normalized,
            "entity_kind": self.entity_kind,
            "char_start": self.char_start,
            "char_end": self.char_end,
            "byte_start": self.byte_start,
            "byte_end": self.byte_end,
        }


@dataclass(frozen=True)
class DialogueTurn:
    """Single inspector dialogue turn in a multi-turn special equipment session."""

    turn_index: int
    utterance: str
    speaker_role: str = "inspector"


@dataclass(frozen=True)
class ResolvedEquipmentState:
    """Carried-over equipment attributes resolved across dialogue turns."""

    equipment_type: str | None = None
    equipment_tag: str | None = None
    pressure_mpa: float | None = None
    medium: str | None = None
    standard_hints: tuple[str, ...] = ()
    anaphora_resolved: bool = False
    resolved_from_turn: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "equipment_type": self.equipment_type,
            "equipment_tag": self.equipment_tag,
            "pressure_mpa": self.pressure_mpa,
            "medium": self.medium,
            "standard_hints": list(self.standard_hints),
            "anaphora_resolved": self.anaphora_resolved,
            "resolved_from_turn": self.resolved_from_turn,
        }


@dataclass(frozen=True)
class TurnResolutionResult:
    """Normalized query, equipment state, and raw-string verified span anchors."""

    raw_query: str
    normalized_query: str
    rewritten_query: str
    equipment_state: ResolvedEquipmentState
    anchors: tuple[SpanAnchor, ...] = field(default_factory=tuple)
    query_tokens: tuple[str, ...] = field(default_factory=tuple)
    alignment_verified: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "raw_query": self.raw_query,
            "normalized_query": self.normalized_query,
            "rewritten_query": self.rewritten_query,
            "equipment_state": self.equipment_state.to_dict(),
            "anchors": [item.to_dict() for item in self.anchors],
            "query_tokens": list(self.query_tokens),
            "alignment_verified": self.alignment_verified,
        }
