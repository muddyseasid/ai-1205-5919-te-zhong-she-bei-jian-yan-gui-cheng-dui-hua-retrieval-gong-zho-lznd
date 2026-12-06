"""M1: Multi-turn boiler/pressure vessel coreference and fullwidth offset resolver."""

from .contracts import (
    DialogueTurn,
    ResolvedEquipmentState,
    SpanAnchor,
    TurnResolutionResult,
)
from .service import VesselTurnResolverService

__all__ = [
    "DialogueTurn",
    "ResolvedEquipmentState",
    "SpanAnchor",
    "TurnResolutionResult",
    "VesselTurnResolverService",
]
