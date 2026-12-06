"""M8 service facade: staged regulation clause release with atomic dual-index switching.

Public entry points
-------------------
* :meth:`RegulationReleaseService.validate_batch` — dry-run gate verdict (no state change).
* :meth:`RegulationReleaseService.publish_batch` — validate then atomically publish;
  rejected batches return ``accepted=False`` and leave the active generation untouched.
* :meth:`RegulationReleaseService.search_keyword` / :meth:`search_semantic` /
  :meth:`search_hybrid` / :meth:`search` — version-bound retrieval over the active
  (or archived) snapshot. Keyword BM25 and semantic hashed-cosine indexes are rebuilt
  together and swapped by reference, so no restart is required and results for one
  regulation never mix old and new clause text.
* :meth:`list_versions` / :meth:`get_snapshot` / :meth:`get_clause` — the previous
  version and revoked original text remain queryable from immutable history.
* :meth:`add_listener` — hook used to propagate the new clause generation into M4/M3/M7
  of the full inspection engine.
"""

from __future__ import annotations

import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from boiler_inspect_rag.core import ReleasePublishError, load_json_resource

from .contracts import (
    STATUS_PUBLISHED,
    STATUS_REJECTED,
    DEFAULT_DENSE_DIM,
    InspectionClauseGroup,
    ReleaseBatchRequest,
    ReleaseClause,
    ReleasePublishResult,
    ReleaseSearchResponse,
    ReleaseSnapshot,
    ReleaseSwitchInfo,
    ReleaseValidationReport,
    ReleaseVersionSummary,
)
from .release_gate import evaluate_release
from .release_index import VersionedSearchView
from .release_journal import ReleaseJournal, utc_now_iso

PublishListener = Callable[[ReleasePublishResult], None]


def load_liquid_ammonia_fixture() -> dict[str, Any]:
    """Load the bundled liquid-ammonia tank partial-revision scenario fixture."""
    return load_json_resource("sample_data/liquid_ammonia_tank_release.json")


def _coerce_group(item: InspectionClauseGroup | Mapping[str, Any]) -> InspectionClauseGroup:
    return item if isinstance(item, InspectionClauseGroup) else InspectionClauseGroup.from_dict(item)


def _coerce_clause(item: ReleaseClause | Mapping[str, Any]) -> ReleaseClause:
    if isinstance(item, ReleaseClause):
        return item
    if hasattr(item, "clause_id") and hasattr(item, "text"):
        return ReleaseClause.from_clause_record(item)
    return ReleaseClause.from_dict(item)


class RegulationReleaseService:
    """Publish partial regulation revisions through the completeness gate and switch indexes atomically."""

    def __init__(
        self,
        clauses: Iterable[ReleaseClause | Mapping[str, Any] | Any] | None = None,
        groups: Iterable[InspectionClauseGroup | Mapping[str, Any]] | None = None,
        journal_path: str | Path | None = None,
        dense_dim: int = DEFAULT_DENSE_DIM,
        baseline_release_id: str = "BASELINE",
    ) -> None:
        self._dense_dim = int(dense_dim)
        self._lock = threading.RLock()
        self._listeners: list[PublishListener] = []
        self._rejection_log: list[dict[str, Any]] = []
        self._switch_log: list[dict[str, Any]] = []
        self._journal = ReleaseJournal(journal_path)

        self._groups: dict[str, InspectionClauseGroup] = {}
        if groups is not None:
            for group in groups:
                coerced = _coerce_group(group)
                self._groups[coerced.group_id] = coerced

        if clauses is None:
            fixture = load_liquid_ammonia_fixture()
            seed_clauses = [ReleaseClause.from_dict(c) for c in fixture.get("base_clauses", [])]
            if groups is None:
                for group in fixture.get("groups", []):
                    coerced = InspectionClauseGroup.from_dict(group)
                    self._groups[coerced.group_id] = coerced
            baseline_family = "TSG-NH3"
            baseline_standard = "TSG-NH3-2019"
            baseline_effective = "2019-05-01"
        else:
            seed_clauses = [_coerce_clause(c) for c in clauses]
            families = [c.family for c in seed_clauses if c.family]
            standards = [c.standard_id for c in seed_clauses if c.standard_id]
            baseline_family = max(set(families), key=families.count) if families else ""
            baseline_standard = max(set(standards), key=standards.count) if standards else ""
            baseline_effective = ""

        baseline = self._make_snapshot(
            release_id=baseline_release_id,
            generation=0,
            published_at=utc_now_iso(),
            family=baseline_family,
            standard_id=baseline_standard,
            base_standard_id=None,
            effective_from=baseline_effective,
            batch_no=0,
            reason="BASELINE_ACTIVE_CORPUS",
            clauses=tuple(sorted(seed_clauses, key=lambda c: c.clause_id)),
            revoked_clauses=(),
            change_counts={},
            parent_generation=None,
        )
        self._history: list[ReleaseSnapshot] = [baseline]
        self._views: dict[str, VersionedSearchView] = {
            baseline.release_id: VersionedSearchView(baseline, dense_dim=self._dense_dim)
        }
        self._active_view: VersionedSearchView = self._views[baseline.release_id]
        self._journal.record(
            {
                "event": "INITIALIZED",
                "generation": 0,
                "release_id": baseline.release_id,
                "clause_count": len(baseline.clauses),
                "group_count": len(self._groups),
            }
        )

    # ------------------------------------------------------------------ setup
    def add_listener(self, listener: PublishListener) -> None:
        """Register a callback invoked after a successful atomic publish (engine propagation)."""
        self._listeners.append(listener)

    # Alias used by some callers / reference naming.
    def attach_publish_listener(self, listener: PublishListener) -> None:
        self.add_listener(listener)

    def register_group(self, group: InspectionClauseGroup | Mapping[str, Any]) -> InspectionClauseGroup:
        coerced = _coerce_group(group)
        self._groups[coerced.group_id] = coerced
        return coerced

    def list_groups(self) -> tuple[InspectionClauseGroup, ...]:
        return tuple(self._groups[k] for k in sorted(self._groups))

    # ------------------------------------------------------------- properties
    @property
    def active_generation(self) -> int:
        return self._active_view.generation

    @property
    def active_config_hash(self) -> str:
        return self._active_view.config_hash

    @property
    def active_release_id(self) -> str:
        return self._active_view.release_id

    @property
    def keyword_generation(self) -> int:
        return self._active_view.generation

    @property
    def semantic_generation(self) -> int:
        return self._active_view.generation

    @property
    def rejection_log(self) -> tuple[dict[str, Any], ...]:
        return tuple(self._rejection_log)

    @property
    def switch_log(self) -> tuple[dict[str, Any], ...]:
        return tuple(self._switch_log)

    @property
    def journal(self) -> ReleaseJournal:
        return self._journal

    # ------------------------------------------------------------- snapshots
    @staticmethod
    def _make_snapshot(**kwargs: Any) -> ReleaseSnapshot:
        from boiler_inspect_rag.core import compute_canonical_hash

        if not kwargs.get("config_hash"):
            kwargs["config_hash"] = compute_canonical_hash(
                {
                    "release_id": kwargs["release_id"],
                    "generation": kwargs["generation"],
                    "family": kwargs.get("family", ""),
                    "standard_id": kwargs.get("standard_id", ""),
                    "clauses": [c.to_dict() for c in kwargs["clauses"]],
                    "revoked": [c.to_dict() for c in kwargs.get("revoked_clauses", ())],
                }
            )
        return ReleaseSnapshot(**kwargs)

    def get_active_snapshot(self) -> ReleaseSnapshot:
        return self._active_view.snapshot

    def get_snapshot(self, release_id: str) -> ReleaseSnapshot | None:
        for snap in self._history:
            if snap.release_id == release_id:
                return snap
        return None

    def list_versions(self, family: str | None = None) -> tuple[ReleaseVersionSummary, ...]:
        summaries: list[ReleaseVersionSummary] = []
        for snap in self._history:
            if family is not None and snap.family != family and not snap.standard_id.startswith(f"{family}-"):
                continue
            summaries.append(
                ReleaseVersionSummary(
                    release_id=snap.release_id,
                    generation=snap.generation,
                    config_hash=snap.config_hash,
                    published_at=snap.published_at,
                    family=snap.family,
                    standard_id=snap.standard_id,
                    effective_from=snap.effective_from,
                    batch_no=snap.batch_no,
                    clause_count=len(snap.clauses),
                    change_counts=dict(snap.change_counts),
                    reason=snap.reason,
                )
            )
        return tuple(summaries)

    def active_clauses(self) -> tuple[ReleaseClause, ...]:
        return self._active_view.snapshot.clauses

    def active_clause_records(self) -> tuple[Any, ...]:
        """M4-compatible ``ClauseRecord`` tuple for downstream full-pipeline search."""
        return tuple(c.to_clause_record() for c in self._active_view.snapshot.clauses)

    def get_clause(
        self,
        clause_id: str,
        release_id: str | None = None,
        generation: int | None = None,
    ) -> ReleaseClause | None:
        """Fetch a clause from the active view or from an immutable archived version."""
        view = self._resolve_view(release_id=release_id, generation=generation)
        return view.get(clause_id) if view is not None else None

    def get_revoked_clause(
        self, clause_id: str, release_id: str | None = None
    ) -> ReleaseClause | None:
        """Return archived revoked original text (the abolished wording stays auditable)."""
        snaps = self._history if release_id is None else [s for s in self._history if s.release_id == release_id]
        for snap in reversed(snaps):
            for clause in snap.revoked_clauses:
                if clause.clause_id == clause_id:
                    return clause
        return None

    def _resolve_view(
        self,
        release_id: str | None = None,
        generation: int | None = None,
    ) -> VersionedSearchView | None:
        if release_id is None and generation is None:
            return self._active_view
        if release_id is not None and release_id in self._views:
            return self._views[release_id]
        for snap in self._history:
            if release_id is not None and snap.release_id == release_id:
                return self._views.get(snap.release_id)
            if generation is not None and snap.generation == generation:
                return self._views.get(snap.release_id)
        return None

    # ------------------------------------------------------------- validation
    def validate_batch(
        self,
        request: ReleaseBatchRequest | Mapping[str, Any],
    ) -> ReleaseValidationReport:
        """Run the publication gate without mutating any state."""
        req = request if isinstance(request, ReleaseBatchRequest) else ReleaseBatchRequest.from_dict(request)
        report, _candidate = evaluate_release(req, self._active_view.snapshot, self._groups)
        return report

    # ------------------------------------------------------------- publishing
    def publish_batch(
        self,
        request: ReleaseBatchRequest | Mapping[str, Any],
        strict: bool = False,
    ) -> ReleasePublishResult:
        """Validate and publish a batch.

        On gate failure the active generation is untouched and a ``REJECTED`` result is
        returned (or ``ReleasePublishError`` raised when ``strict=True``). On success the
        new snapshot/view is swapped atomically and listeners are notified.
        """
        req = request if isinstance(request, ReleaseBatchRequest) else ReleaseBatchRequest.from_dict(request)
        with self._lock:
            current = self._active_view.snapshot
            report, candidate = evaluate_release(req, current, self._groups)

            if not report.valid:
                rejection_payload = {
                    "event": "RELEASE_REJECTED",
                    "release_id": req.release_id,
                    "family": req.family,
                    "generation_before": current.generation,
                    "rejection_codes": list(report.rejection_codes),
                    "rejections": [r.to_dict() for r in report.rejections],
                    "request": req.to_dict(),
                }
                self._rejection_log.append(rejection_payload)
                self._journal.record(rejection_payload)
                result = ReleasePublishResult(
                    accepted=False,
                    status=STATUS_REJECTED,
                    release_id=req.release_id,
                    report=report,
                    generation=current.generation,
                    config_hash=current.config_hash,
                )
                if strict:
                    first = report.first_rejection
                    assert first is not None
                    raise ReleasePublishError(
                        code=first.code,
                        message=first.message,
                        details={"release_id": req.release_id, "rejections": [r.to_dict() for r in report.rejections]},
                    )
                return result

            now = utc_now_iso()
            snapshot = self._make_snapshot(
                release_id=req.release_id,
                generation=candidate.generation,
                config_hash=report.config_hash,
                published_at=now,
                family=req.family,
                standard_id=req.new_standard_id,
                base_standard_id=req.base_standard_id,
                effective_from=req.effective_from,
                batch_no=req.batch_no,
                reason=req.reason,
                clauses=candidate.clauses,
                revoked_clauses=candidate.revoked_clauses,
                change_counts=dict(candidate.change_counts),
                parent_generation=current.generation,
            )
            new_view = VersionedSearchView(snapshot, dense_dim=self._dense_dim)

            # Atomic reference swap: keyword + semantic indexes switch together.
            self._history.append(snapshot)
            self._views[snapshot.release_id] = new_view
            self._active_view = new_view

            switch = ReleaseSwitchInfo(
                generation=snapshot.generation,
                config_hash=snapshot.config_hash,
                release_id=snapshot.release_id,
                keyword_index_generation=new_view.generation,
                semantic_index_generation=new_view.generation,
                switched_at=now,
                corpus_clause_count=len(snapshot.clauses),
            )
            switch_payload = {"event": "RELEASE_PUBLISHED", **switch.to_dict(), "change_counts": dict(snapshot.change_counts)}
            self._switch_log.append(switch_payload)
            self._journal.record(switch_payload)

            result = ReleasePublishResult(
                accepted=True,
                status=STATUS_PUBLISHED,
                release_id=snapshot.release_id,
                report=report,
                generation=snapshot.generation,
                config_hash=snapshot.config_hash,
                snapshot=snapshot,
                switch=switch,
            )

            callback_errors: list[str] = []
            for listener in list(self._listeners):
                try:
                    listener(result)
                except Exception as exc:  # noqa: BLE001 - propagation must not roll back the atomic switch
                    callback_errors.append(f"{type(exc).__name__}: {exc}")
            if callback_errors:
                # Re-emit switch info with listener errors for observability.
                object.__setattr__(switch, "callback_errors", tuple(callback_errors))
                self._switch_log[-1]["callback_errors"] = callback_errors
            return result

    # Backward-friendly aliases for likely caller naming.
    def publish(self, request: ReleaseBatchRequest | Mapping[str, Any], strict: bool = False) -> ReleasePublishResult:
        return self.publish_batch(request, strict=strict)

    def publish_release(self, request: ReleaseBatchRequest | Mapping[str, Any], strict: bool = False) -> ReleasePublishResult:
        return self.publish_batch(request, strict=strict)

    def release(self, request: ReleaseBatchRequest | Mapping[str, Any], strict: bool = False) -> ReleasePublishResult:
        return self.publish_batch(request, strict=strict)

    def submit_batch(self, request: ReleaseBatchRequest | Mapping[str, Any], strict: bool = False) -> ReleasePublishResult:
        return self.publish_batch(request, strict=strict)

    def release_batch(self, request: ReleaseBatchRequest | Mapping[str, Any], strict: bool = False) -> ReleasePublishResult:
        return self.publish_batch(request, strict=strict)

    def create_release(self, request: ReleaseBatchRequest | Mapping[str, Any], strict: bool = False) -> ReleasePublishResult:
        return self.publish_batch(request, strict=strict)

    # ------------------------------------------------------------- search
    def search_keyword(
        self,
        query: str,
        family: str | None = None,
        top_k: int = 5,
        release_id: str | None = None,
        generation: int | None = None,
    ) -> ReleaseSearchResponse:
        return self._search(query=query, mode="keyword", family=family, top_k=top_k,
                            release_id=release_id, generation=generation)

    def keyword_search(
        self, query: str, family: str | None = None, top_k: int = 5,
        release_id: str | None = None, generation: int | None = None,
    ) -> ReleaseSearchResponse:
        return self.search_keyword(query, family=family, top_k=top_k, release_id=release_id, generation=generation)

    def search_semantic(
        self,
        query: str,
        family: str | None = None,
        top_k: int = 5,
        release_id: str | None = None,
        generation: int | None = None,
    ) -> ReleaseSearchResponse:
        return self._search(query=query, mode="semantic", family=family, top_k=top_k,
                            release_id=release_id, generation=generation)

    def semantic_search(
        self, query: str, family: str | None = None, top_k: int = 5,
        release_id: str | None = None, generation: int | None = None,
    ) -> ReleaseSearchResponse:
        return self.search_semantic(query, family=family, top_k=top_k, release_id=release_id, generation=generation)

    def search_hybrid(
        self,
        query: str,
        family: str | None = None,
        top_k: int = 5,
        release_id: str | None = None,
        generation: int | None = None,
    ) -> ReleaseSearchResponse:
        return self._search(query=query, mode="hybrid", family=family, top_k=top_k,
                            release_id=release_id, generation=generation)

    def search(
        self,
        query: str,
        mode: str = "hybrid",
        family: str | None = None,
        top_k: int = 5,
        release_id: str | None = None,
        generation: int | None = None,
    ) -> ReleaseSearchResponse:
        mode_norm = (mode or "hybrid").strip().lower()
        if mode_norm in ("keyword", "sparse", "bm25"):
            mode_norm = "keyword"
        elif mode_norm in ("semantic", "dense", "cosine", "vector"):
            mode_norm = "semantic"
        else:
            mode_norm = "hybrid"
        return self._search(query=query, mode=mode_norm, family=family, top_k=top_k,
                            release_id=release_id, generation=generation)

    def _search(
        self,
        query: str,
        mode: str,
        family: str | None,
        top_k: int,
        release_id: str | None,
        generation: int | None,
    ) -> ReleaseSearchResponse:
        view = self._resolve_view(release_id=release_id, generation=generation) or self._active_view
        k = max(1, min(int(top_k or 5), 50))
        if mode == "keyword":
            ranked = view.rank_keyword(query, family=family, top_k=k)
        elif mode == "semantic":
            ranked = view.rank_semantic(query, family=family, top_k=k)
        else:
            ranked = view.rank_hybrid(query, family=family, top_k=k)
        hits = tuple(view.to_hits(ranked, mode=mode))
        return ReleaseSearchResponse(
            mode=mode,
            query=query,
            generation=view.generation,
            config_hash=view.config_hash,
            release_id=view.release_id,
            hits=hits,
            total_corpus=view.clause_count,
            family_filter=family,
            keyword_generation=view.generation,
            semantic_generation=view.generation,
        )

    # ------------------------------------------------------------- export
    def export_ledger(self, target_path: str | Path) -> Path:
        """Atomically export versions, rejection attempts, switch events, and groups."""
        ledger = {
            "exported_at": utc_now_iso(),
            "active_generation": self.active_generation,
            "active_config_hash": self.active_config_hash,
            "active_release_id": self.active_release_id,
            "groups": [g.to_dict() for g in self.list_groups()],
            "versions": [v.to_dict() for v in self.list_versions()],
            "switch_events": list(self._switch_log),
            "rejected_attempts": list(self._rejection_log),
            "journal_events": self._journal.read_events(),
        }
        return self._journal.export_ledger(target_path, ledger)

    def close(self) -> None:
        """No persistent handle is held; provided for symmetric lifecycle APIs."""
        return None


# Descriptive alias matching the M8 module's batch-oriented naming.
ClauseReleaseBatchService = RegulationReleaseService
ReleaseBatchService = RegulationReleaseService
ClauseReleaseService = RegulationReleaseService
ReleasePublisherService = RegulationReleaseService
RegulationReleaseBatchService = RegulationReleaseService


def build_service_from_fixture(
    fixture: Mapping[str, Any] | None = None,
    journal_path: str | Path | None = None,
) -> RegulationReleaseService:
    """Build the default liquid-ammonia release service from the bundled fixture."""
    data = dict(fixture) if fixture is not None else load_liquid_ammonia_fixture()
    service = RegulationReleaseService(
        clauses=data.get("base_clauses", []),
        groups=data.get("groups", []),
        journal_path=journal_path,
    )
    return service
