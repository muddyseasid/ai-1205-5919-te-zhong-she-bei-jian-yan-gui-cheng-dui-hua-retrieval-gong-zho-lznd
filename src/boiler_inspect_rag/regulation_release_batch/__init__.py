"""M8 alias package: ``regulation_release_batch`` (canonical: regulation_release)."""

from boiler_inspect_rag.regulation_release import *  # noqa: F401,F403
from boiler_inspect_rag.regulation_release import (
    RegulationReleaseService,
    ReleaseBatchRequest,
    ReleaseClause,
    InspectionClauseGroup,
    run_liquid_ammonia_release_scenario,
)

RegulationReleaseBatchService = RegulationReleaseService
StandardReleaseService = RegulationReleaseService
RegulationReleasePublisher = RegulationReleaseService

__all__ = [
    "RegulationReleaseService",
    "RegulationReleaseBatchService",
    "StandardReleaseService",
    "RegulationReleasePublisher",
    "ReleaseBatchRequest",
    "ReleaseClause",
    "InspectionClauseGroup",
    "run_liquid_ammonia_release_scenario",
]
