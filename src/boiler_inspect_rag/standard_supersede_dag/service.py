"""Service facade for M3 standard supersession DAG, interval checks, and epoch cache."""

from __future__ import annotations

from typing import Any, Iterable, Mapping

from boiler_inspect_rag.core import (
    IntervalOverlapError,
    SupersedeCycleError,
    compute_canonical_hash,
    load_sample_corpus,
)

from .contracts import (
    LineageResolution,
    StandardEpochRecord,
    SupersedeValidationReport,
)
from .supersede_graph import (
    compute_topological_order,
    detect_interval_overlaps,
    detect_supersede_cycles,
)


class StandardSupersedeDagService:
    """Validate TSG/NB/T standard DAGs and resolve active versions bound to epoch config_hash."""

    def __init__(
        self,
        standards: Iterable[StandardEpochRecord | Mapping[str, Any]] | None = None,
        epoch_config_hash: str | None = None,
    ) -> None:
        if standards is None:
            raw_standards = load_sample_corpus().get("standards", [])
        else:
            raw_standards = list(standards)
        self._records: dict[str, StandardEpochRecord] = {}
        self._replaced_by: dict[str, list[str]] = {}
        self._lineage_cache: dict[tuple[str, str, str], LineageResolution] = {}
        self._epoch_revision: int = 1
        self._epoch_config_hash: str = epoch_config_hash or ""
        self._load_records(raw_standards, explicit_hash=epoch_config_hash)

    def _coerce(self, item: StandardEpochRecord | Mapping[str, Any]) -> StandardEpochRecord:
        if isinstance(item, StandardEpochRecord):
            return item
        return StandardEpochRecord(
            standard_id=str(item["standard_id"]),
            family=str(item["family"]),
            version=str(item.get("version", "")),
            title=str(item.get("title", "")),
            status=str(item.get("status", "ACTIVE")).upper(),
            effective_from=str(item["effective_from"]),
            effective_until=item.get("effective_until"),
            supersedes_id=item.get("supersedes_id"),
        )

    def _load_records(
        self,
        raw_standards: Iterable[StandardEpochRecord | Mapping[str, Any]],
        explicit_hash: str | None = None,
    ) -> None:
        coerced = [self._coerce(item) for item in raw_standards]
        self._records = {rec.standard_id: rec for rec in coerced}
        self._replaced_by = {sid: [] for sid in self._records}
        for rec in coerced:
            if rec.supersedes_id and rec.supersedes_id in self._records:
                self._replaced_by[rec.supersedes_id].append(rec.standard_id)
        for sid in self._replaced_by:
            self._replaced_by[sid].sort()

        if explicit_hash:
            self._epoch_config_hash = explicit_hash
        else:
            snapshot = [self._records[k].to_dict() for k in sorted(self._records)]
            self._epoch_config_hash = compute_canonical_hash(snapshot)

    @property
    def epoch_config_hash(self) -> str:
        return self._epoch_config_hash

    @property
    def epoch_revision(self) -> int:
        return self._epoch_revision

    @property
    def cache_size(self) -> int:
        return len(self._lineage_cache)

    def sync_epoch_state(
        self,
        epoch_config_hash: str,
        epoch_revision: int,
        standards: Iterable[StandardEpochRecord | Mapping[str, Any]],
    ) -> None:
        """Receive epoch broadcast from M6 and invalidate stale cached lineages."""
        if epoch_config_hash != self._epoch_config_hash:
            self._lineage_cache.clear()
        self._epoch_revision = epoch_revision
        self._load_records(standards, explicit_hash=epoch_config_hash)

    def build_edges(self, extra_edges: Iterable[tuple[str, str]] = ()) -> list[tuple[str, str]]:
        """Build directed edges (old_standard -> replacing_standard)."""
        edges: list[tuple[str, str]] = []
        for rec in self._records.values():
            if rec.supersedes_id:
                edges.append((rec.supersedes_id, rec.standard_id))
        edges.extend(extra_edges)
        return edges

    def validate_graph(
        self,
        extra_edges: Iterable[tuple[str, str]] = (),
        raise_on_error: bool = False,
    ) -> SupersedeValidationReport:
        """Run Tarjan/DFS cycle check and half-open interval check."""
        edges = self.build_edges(extra_edges=extra_edges)
        cycles = tuple(detect_supersede_cycles(edges))
        overlaps = tuple(detect_interval_overlaps(list(self._records.values())))
        topo = () if cycles else compute_topological_order(self._records.keys(), edges)

        if raise_on_error and cycles:
            raise SupersedeCycleError(
                code="ERR_SUPERSEDE_CYCLE",
                message=f"Standard supersession cycle detected: {' -> '.join(cycles[0])}",
                details={"cycles": [list(c) for c in cycles]},
            )
        if raise_on_error and overlaps:
            raise IntervalOverlapError(
                code=overlaps[0].reason_code,
                message=f"Overlapping effective intervals in family {overlaps[0].family}",
                details={"overlaps": [o.to_dict() for o in overlaps]},
            )

        return SupersedeValidationReport(
            valid=(not cycles and not overlaps),
            cycles=cycles,
            overlaps=overlaps,
            topological_order=topo,
            epoch_config_hash=self._epoch_config_hash,
        )

    def resolve_standard(
        self,
        standard_id: str,
        as_of_date: str = "2026-12-01",
    ) -> LineageResolution:
        """Resolve whether a standard is active on as_of_date or superseded by a successor."""
        cache_key = (self._epoch_config_hash, standard_id, as_of_date)
        cached = self._lineage_cache.get(cache_key)
        if cached is not None:
            return cached

        rec = self._records.get(standard_id)
        if rec is None:
            res = LineageResolution(
                queried_standard_id=standard_id,
                resolved_standard_id=None,
                is_active=False,
                status="UNKNOWN",
                lineage_chain=(standard_id,),
                epoch_config_hash=self._epoch_config_hash,
                reason_code="ERR_UNKNOWN_STANDARD",
            )
            self._lineage_cache[cache_key] = res
            return res

        if rec.is_effective_on(as_of_date):
            res = LineageResolution(
                queried_standard_id=standard_id,
                resolved_standard_id=rec.standard_id,
                is_active=True,
                status=rec.status,
                lineage_chain=(rec.standard_id,),
                epoch_config_hash=self._epoch_config_hash,
                reason_code="STANDARD_ACTIVE",
            )
            self._lineage_cache[cache_key] = res
            return res

        # Traverse forward along replacement edges with cycle guard
        chain: list[str] = [standard_id]
        visited: set[str] = {standard_id}
        frontier: list[str] = list(self._replaced_by.get(standard_id, ()))
        resolved_id: str | None = None

        while frontier:
            nxt_id = frontier.pop(0)
            if nxt_id in visited:
                continue
            visited.add(nxt_id)
            chain.append(nxt_id)
            nxt_rec = self._records.get(nxt_id)
            if nxt_rec is not None and nxt_rec.is_effective_on(as_of_date):
                resolved_id = nxt_id
                break
            for child in self._replaced_by.get(nxt_id, ()):
                if child not in visited:
                    frontier.append(child)

        reason = (
            "STANDARD_SUPERSEDED_BY_SUCCESSOR"
            if resolved_id is not None
            else f"STANDARD_{rec.status}_NO_ACTIVE_SUCCESSOR"
        )
        res = LineageResolution(
            queried_standard_id=standard_id,
            resolved_standard_id=resolved_id,
            is_active=False,
            status=rec.status,
            lineage_chain=tuple(chain),
            epoch_config_hash=self._epoch_config_hash,
            reason_code=reason,
        )
        self._lineage_cache[cache_key] = res
        return res

    def active_standard_ids(self, as_of_date: str = "2026-12-01") -> tuple[str, ...]:
        """Return sorted IDs of all standards currently active on as_of_date."""
        return tuple(
            sid
            for sid, rec in sorted(self._records.items())
            if rec.is_effective_on(as_of_date)
        )

    def list_standards(self) -> tuple[StandardEpochRecord, ...]:
        """Return all registered standard epoch records."""
        return tuple(self._records[k] for k in sorted(self._records))
