"""M3: Standard supersession DAG cycle detection, half-open interval checks, and epoch cache."""

from .contracts import (
    IntervalOverlapConflict,
    LineageResolution,
    StandardEpochRecord,
    SupersedeValidationReport,
)
from .service import StandardSupersedeDagService

__all__ = [
    "IntervalOverlapConflict",
    "LineageResolution",
    "StandardEpochRecord",
    "StandardSupersedeDagService",
    "SupersedeValidationReport",
]
