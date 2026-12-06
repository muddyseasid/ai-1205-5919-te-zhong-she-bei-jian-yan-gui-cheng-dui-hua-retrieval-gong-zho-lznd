"""Bridge M8 release service into the existing M1..M7 inspection engine.

The bridge keeps the module DAG acyclic (M8 -> M3/M4/M7 via their public service
facades). After every successful M8 publish it:

1. rebuilds the M4 keyword+semantic corpus from the new immutable release snapshot
   (``replace_corpus`` builds both indexes offline and swaps maps);
2. synchronizes M3 standard records so the full ask pipeline's active-version checks
   resolve the new regulation id and retire the old one;
3. writes an M7 epoch-sync audit event.

The M6 WAL epoch path can additionally perform the authoritative document-level
supersede broadcast (used by the liquid-ammonia scenario for end-to-end hash parity).
"""

from __future__ import annotations

from typing import Any, Mapping

from boiler_inspect_rag.core import compute_canonical_hash

from .contracts import ReleaseClause
from .service import RegulationReleaseService, load_liquid_ammonia_fixture


def fixture_standard_records(fixture: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
    """Return the ammonia fixture standard rows as plain dicts."""
    data = fixture if fixture is not None else load_liquid_ammonia_fixture()
    return [dict(row) for row in data.get("standards", [])]


def apply_release_standard_transition(
    standards: list[dict[str, Any]],
    *,
    base_standard_id: str,
    new_standard_id: str,
    effective_from: str,
    family: str | None = None,
) -> list[dict[str, Any]]:
    """Apply the clause-release-driven standard lifecycle transition to standard rows."""
    by_id = {str(row["standard_id"]): dict(row) for row in standards}
    if base_standard_id in by_id:
        by_id[base_standard_id]["status"] = "SUPERSEDED"
        by_id[base_standard_id]["effective_until"] = effective_from
    if new_standard_id in by_id:
        row = by_id[new_standard_id]
        row["status"] = "ACTIVE"
        row["effective_from"] = effective_from
        row["effective_until"] = None
        row["supersedes_id"] = base_standard_id
        if family:
            row["family"] = family
    else:
        by_id[new_standard_id] = {
            "standard_id": new_standard_id,
            "family": family or (by_id.get(base_standard_id, {}).get("family", "")),
            "version": effective_from[:4],
            "title": f"{new_standard_id}（局部修订版）",
            "status": "ACTIVE",
            "effective_from": effective_from,
            "effective_until": None,
            "supersedes_id": base_standard_id,
        }
    return sorted(by_id.values(), key=lambda row: str(row["standard_id"]))


def sync_engine_standards_for_result(
    engine: Any,
    result: Any,
    fixture: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Sync M3 with the fixture standards plus the transition carried by a publish result."""
    snap = result.snapshot
    standards = [record.to_dict() for record in engine.supersede_dag.list_standards()]
    existing_ids = {row["standard_id"] for row in standards}
    for row in fixture_standard_records(fixture):
        if row["standard_id"] not in existing_ids:
            standards.append(row)
            existing_ids.add(row["standard_id"])
    standards = apply_release_standard_transition(
        standards,
        base_standard_id=snap.base_standard_id or "",
        new_standard_id=snap.standard_id,
        effective_from=snap.effective_from,
        family=snap.family or None,
    )
    engine.supersede_dag.sync_epoch_state(
        epoch_config_hash=result.config_hash or f"release-gen-{result.generation}",
        epoch_revision=int(result.generation or 1),
        standards=standards,
    )
    return standards


def wire_release_to_engine(
    engine: Any,
    release_service: RegulationReleaseService,
    fixture: Mapping[str, Any] | None = None,
    *,
    sync_dag: bool = True,
    sync_dossier: bool = True,
) -> RegulationReleaseService:
    """Register the publish listener that switches M4/M3/M7 to each new release generation."""
    fixture_data = fixture if fixture is not None else load_liquid_ammonia_fixture()

    def _on_published(result: Any) -> None:
        if not getattr(result, "accepted", False) or result.snapshot is None:
            return
        # 1) Keyword + semantic corpus switch inside M4 (both indexes rebuilt together).
        engine.clause_search.replace_corpus(release_service.active_clause_records())
        # 2) Active-standard resolution for the M5 citation verifier.
        if sync_dag and hasattr(engine, "supersede_dag"):
            sync_engine_standards_for_result(engine, result, fixture_data)
        # 3) Audit broadcast into M7.
        if sync_dossier and hasattr(engine, "dossier_service"):
            engine.dossier_service.sync_epoch_hash(
                new_config_hash=result.config_hash or f"release-gen-{result.generation}",
                new_revision=int(result.generation or 1),
                action="RELEASE_BATCH_PUBLISHED",
                detail=f"{result.release_id} generation={result.generation}",
            )

    release_service.add_listener(_on_published)
    return release_service


def sync_baseline_standards_to_dag(engine: Any, fixture_data: Mapping[str, Any]) -> None:
    """Register fixture standards in M3 in their pre-release lifecycle state."""
    standards = [record.to_dict() for record in engine.supersede_dag.list_standards()]
    existing_ids = {row["standard_id"] for row in standards}
    for row in fixture_data.get("standards", []):
        if row["standard_id"] not in existing_ids:
            standards.append(dict(row))
    standards.sort(key=lambda row: str(row["standard_id"]))
    engine.supersede_dag.sync_epoch_state(
        epoch_config_hash=compute_canonical_hash({"standards": standards}),
        epoch_revision=int(engine.supersede_dag.epoch_revision or 1),
        standards=standards,
    )


def build_engine_release_service(engine: Any, fixture: Mapping[str, Any] | None = None) -> RegulationReleaseService:
    """Create an M8 service seeded with the engine's current M4 corpus plus ammonia base clauses.

    The seeded baseline corpus is immediately pushed into M4 and the fixture standard
    lifecycle rows are registered in M3, so the full M1..M7 pipeline is coherent before
    the first release; subsequent publishes switch M4/M3/M7 through the registered listener.
    The service is also attached as ``engine._release_service`` so
    ``BoilerInspectEngine.get_release_service`` reuses this exact instance.
    """
    data = fixture if fixture is not None else load_liquid_ammonia_fixture()
    seed_clauses = list(engine.clause_search.list_clauses())
    seed_clauses.extend(ReleaseClause.from_dict(row) for row in data.get("base_clauses", []))
    service = RegulationReleaseService(clauses=seed_clauses, groups=data.get("groups", []))
    wire_release_to_engine(engine, service, data)
    engine.clause_search.replace_corpus(service.active_clause_records())
    sync_baseline_standards_to_dag(engine, data)
    if hasattr(engine, "_release_service"):
        engine._release_service = service
    return service
