"""M8 alias package: ``clause_release_batch``.

The canonical implementation lives in :mod:`boiler_inspect_rag.regulation_release`;
this package re-exports its public API so callers using the batch-oriented module name
(and reference tests written against that name) resolve the same implementation.
"""

from boiler_inspect_rag.regulation_release import *  # noqa: F401,F403
from boiler_inspect_rag.regulation_release import (
    ClauseReleaseBatchService,
    InspectionClauseGroup,
    RegulationReleaseService,
    ReleaseBatchRequest,
    ReleaseClause,
    ReleasePublishResult,
    ReleaseSearchResponse,
    ReleaseSnapshot,
    ReleaseValidationReport,
    run_liquid_ammonia_release_scenario,
)

# Batch-oriented class aliases.
ClauseReleaseBatchService = ClauseReleaseBatchService
ReleaseBatchService = RegulationReleaseService
ClauseBatchService = RegulationReleaseService
PublishGateService = RegulationReleaseService

__all__ = [
    "RegulationReleaseService",
    "ClauseReleaseBatchService",
    "ReleaseBatchService",
    "ClauseBatchService",
    "PublishGateService",
    "ReleaseBatchRequest",
    "ReleaseClause",
    "InspectionClauseGroup",
    "ReleasePublishResult",
    "ReleaseValidationReport",
    "ReleaseSnapshot",
    "ReleaseSearchResponse",
    "run_liquid_ammonia_release_scenario",
]
