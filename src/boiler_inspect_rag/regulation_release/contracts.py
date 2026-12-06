"""M8 contracts: clause-level partial-revision release batches and co-required check groups.

The module models the business rule behind the liquid-ammonia tank regulation switch:

* A regulation is revised in several *batches* (批次稿件); a batch may go live as soon
  as the inspection-item clause bundles it touches are complete and citable.
* Every published batch produces an immutable clause snapshot with a monotonic
  ``generation`` / ``config_hash``; keyword (BM25) and semantic (feature-hashed cosine)
  indexes are rebuilt from that one snapshot and swapped atomically.
* Rejected batches never mutate the active snapshot, so the previous version stays
  queryable. Carried-over (沿用) clauses are merged forward and never silently deleted;
  amended/revoked original text is archived and disappears from the active corpus.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any, Mapping, Sequence

# --- Change actions -------------------------------------------------------

ACTION_ADDED = "ADDED"  # 新增条文
ACTION_AMENDED = "AMENDED"  # 修订条文（同一 sense 的原文被替换，旧原文废止）
ACTION_CARRIED_OVER = "CARRIED_OVER"  # 沿用条文（局部修订未改动，必须保留）
ACTION_REVOKED = "REVOKED"  # 废止条文

RELEASE_ACTIONS: tuple[str, ...] = (
    ACTION_ADDED,
    ACTION_AMENDED,
    ACTION_CARRIED_OVER,
    ACTION_REVOKED,
)

# Tolerant aliases so payloads written by different callers/tests all normalize.
ACTION_ALIASES: dict[str, str] = {
    "ADD": ACTION_ADDED,
    "ADDED_CLAUSE": ACTION_ADDED,
    "NEW": ACTION_ADDED,
    "INSERT": ACTION_ADDED,
    "CREATE": ACTION_ADDED,
    "AMEND": ACTION_AMENDED,
    "AMENDED_CLAUSE": ACTION_AMENDED,
    "REVISED": ACTION_AMENDED,
    "REVISION": ACTION_AMENDED,
    "MODIFIED": ACTION_AMENDED,
    "UPDATE": ACTION_AMENDED,
    "REPLACE": ACTION_AMENDED,
    "CARRIED": ACTION_CARRIED_OVER,
    "CARRIED_FORWARD": ACTION_CARRIED_OVER,
    "CARRY_OVER": ACTION_CARRIED_OVER,
    "RETAINED": ACTION_CARRIED_OVER,
    "KEPT": ACTION_CARRIED_OVER,
    "UNCHANGED": ACTION_CARRIED_OVER,
    "REVOKE": ACTION_REVOKED,
    "REVOKED_CLAUSE": ACTION_REVOKED,
    "ABOLISHED": ACTION_REVOKED,
    "DELETED": ACTION_REVOKED,
    "REMOVED": ACTION_REVOKED,
    "WITHDRAWN": ACTION_REVOKED,
}

# --- Publish status / error codes ----------------------------------------

STATUS_PUBLISHED = "PUBLISHED"
STATUS_REJECTED = "REJECTED"

ERR_RELEASE_INVALID_REQUEST = "ERR_RELEASE_INVALID_REQUEST"
ERR_RELEASE_INVALID_EFFECTIVE_DATE = "ERR_RELEASE_INVALID_EFFECTIVE_DATE"
ERR_RELEASE_NO_CITABLE_CLAUSES = "ERR_RELEASE_NO_CITABLE_CLAUSES"
ERR_RELEASE_EMPTY_RESULT = "ERR_RELEASE_EMPTY_RESULT"
ERR_RELEASE_DUPLICATE_CHANGE = "ERR_RELEASE_DUPLICATE_CHANGE"
ERR_RELEASE_UNKNOWN_ACTION = "ERR_RELEASE_UNKNOWN_CHANGE_ACTION"
ERR_RELEASE_CLAUSE_NOT_FOUND = "ERR_RELEASE_CLAUSE_NOT_FOUND"
ERR_RELEASE_UNKNOWN_GROUP = "ERR_RELEASE_UNKNOWN_CHECK_GROUP"
ERR_RELEASE_CARRIED_TEXT_MISMATCH = "ERR_RELEASE_CARRIED_TEXT_MISMATCH"
ERR_RELEASE_CARRIED_CLAUSE_DROPPED = "ERR_RELEASE_CARRIED_CLAUSE_DROPPED"
ERR_RELEASE_OLD_TEXT_NOT_REVOKED = "ERR_RELEASE_OLD_TEXT_NOT_REVOKED"
ERR_RELEASE_GROUP_INCOMPLETE = "ERR_RELEASE_CO_REQUIRED_GROUP_INCOMPLETE"
ERR_STALE_RELEASE_GENERATION = "ERR_STALE_RELEASE_GENERATION"

DEFAULT_DENSE_DIM = 64


def normalize_action(raw: str | None) -> str:
    """Normalize a change-action label; return ``""`` when unrecognized."""
    if raw is None:
        return ""
    token = str(raw).strip().upper().replace("-", "_").replace(" ", "_")
    if token in RELEASE_ACTIONS:
        return token
    return ACTION_ALIASES.get(token, "")


@dataclass(frozen=True)
class ReleaseClause:
    """One citable regulation clause in a release draft or an immutable snapshot."""

    clause_id: str
    text: str
    standard_id: str = ""
    family: str = ""
    section_code: str = ""
    equipment_types: tuple[str, ...] = ()
    allowed_trades: tuple[str, ...] = ()
    security_tier: str = "INTERNAL_TECH"
    pressure_min_mpa: float = 0.0
    pressure_max_mpa: float = 100.0
    inspection_action: str = ""
    acceptance_metric: str = ""
    # Release provenance / versioning
    action: str = ""  # ADDED / AMENDED / CARRIED_OVER / REVOKED at last change
    clause_revision: int = 1
    source_standard_id: str | None = None
    replaces_clause_id: str | None = None
    carried: bool = False
    release_id: str | None = None

    @property
    def citable(self) -> bool:
        """A clause is citable only when it carries non-blank original text."""
        return bool(self.text and self.text.strip())

    def to_clause_record(self) -> Any:
        """Convert to M4 ``ClauseRecord`` for the existing hybrid search pipeline."""
        from boiler_inspect_rag.pressure_clause_search.contracts import ClauseRecord

        return ClauseRecord(
            clause_id=self.clause_id,
            standard_id=self.standard_id,
            section_code=self.section_code,
            equipment_types=tuple(self.equipment_types),
            allowed_trades=tuple(self.allowed_trades),
            security_tier=self.security_tier,
            pressure_min_mpa=float(self.pressure_min_mpa or 0.0),
            pressure_max_mpa=float(self.pressure_max_mpa or 100.0),
            inspection_action=self.inspection_action,
            acceptance_metric=self.acceptance_metric,
            text=self.text,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "clause_id": self.clause_id,
            "text": self.text,
            "standard_id": self.standard_id,
            "family": self.family,
            "section_code": self.section_code,
            "equipment_types": list(self.equipment_types),
            "allowed_trades": list(self.allowed_trades),
            "security_tier": self.security_tier,
            "pressure_min_mpa": self.pressure_min_mpa,
            "pressure_max_mpa": self.pressure_max_mpa,
            "inspection_action": self.inspection_action,
            "acceptance_metric": self.acceptance_metric,
            "action": self.action,
            "clause_revision": self.clause_revision,
            "source_standard_id": self.source_standard_id,
            "replaces_clause_id": self.replaces_clause_id,
            "carried": self.carried,
            "release_id": self.release_id,
            "citable": self.citable,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ReleaseClause":
        return cls(
            clause_id=str(data["clause_id"]),
            text=str(data.get("text", "") or ""),
            standard_id=str(data.get("standard_id", "") or ""),
            family=str(data.get("family", "") or ""),
            section_code=str(data.get("section_code", "") or ""),
            equipment_types=tuple(str(x) for x in data.get("equipment_types", ()) or ()),
            allowed_trades=tuple(str(x) for x in data.get("allowed_trades", ()) or ()),
            security_tier=str(data.get("security_tier", "INTERNAL_TECH") or "INTERNAL_TECH"),
            pressure_min_mpa=float(data.get("pressure_min_mpa", 0.0) or 0.0),
            pressure_max_mpa=float(data.get("pressure_max_mpa", 100.0) or 100.0),
            inspection_action=str(data.get("inspection_action", "") or ""),
            acceptance_metric=str(data.get("acceptance_metric", "") or ""),
            action=normalize_action(data.get("action")) or str(data.get("action", "") or "").upper(),
            clause_revision=int(data.get("clause_revision", 1) or 1),
            source_standard_id=data.get("source_standard_id"),
            replaces_clause_id=data.get("replaces_clause_id"),
            carried=bool(data.get("carried", False)),
            release_id=data.get("release_id"),
        )

    @classmethod
    def from_clause_record(cls, record: Any, family: str = "", action: str = "") -> "ReleaseClause":
        """Adapt an M4 ``ClauseRecord`` (or any compatible object) into a release clause."""
        return cls(
            clause_id=record.clause_id,
            text=record.text,
            standard_id=record.standard_id,
            family=family,
            section_code=getattr(record, "section_code", ""),
            equipment_types=tuple(getattr(record, "equipment_types", ())),
            allowed_trades=tuple(getattr(record, "allowed_trades", ())),
            security_tier=getattr(record, "security_tier", "INTERNAL_TECH"),
            pressure_min_mpa=float(getattr(record, "pressure_min_mpa", 0.0)),
            pressure_max_mpa=float(getattr(record, "pressure_max_mpa", 100.0)),
            inspection_action=getattr(record, "inspection_action", ""),
            acceptance_metric=getattr(record, "acceptance_metric", ""),
            action=action,
        )


@dataclass(frozen=True)
class InspectionClauseGroup:
    """A co-required bundle: clauses that must be reviewed together for one inspection item."""

    group_id: str
    inspection_item: str
    standard_family: str
    required_clause_ids: tuple[str, ...]
    description: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "group_id": self.group_id,
            "inspection_item": self.inspection_item,
            "standard_family": self.standard_family,
            "required_clause_ids": list(self.required_clause_ids),
            "description": self.description,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "InspectionClauseGroup":
        required = data.get("required_clause_ids", ()) or ()
        if isinstance(required, str):
            required = [required]
        return cls(
            group_id=str(data["group_id"]),
            inspection_item=str(data.get("inspection_item", "") or ""),
            standard_family=str(data.get("standard_family", "") or ""),
            required_clause_ids=tuple(str(x) for x in required),
            description=str(data.get("description", "") or ""),
        )


@dataclass(frozen=True)
class ReleaseBatchRequest:
    """One staged partial-revision publication request (one batch of draft clauses)."""

    release_id: str
    family: str
    new_standard_id: str
    base_standard_id: str
    effective_from: str
    changes: tuple[ReleaseClause, ...] = ()
    group_ids: tuple[str, ...] = ()
    groups: tuple[InspectionClauseGroup, ...] = ()
    batch_no: int = 1
    expected_generation: int | None = None
    reason: str = "REGULATION_PARTIAL_REVISION"
    published_by: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "release_id": self.release_id,
            "family": self.family,
            "new_standard_id": self.new_standard_id,
            "base_standard_id": self.base_standard_id,
            "effective_from": self.effective_from,
            "batch_no": self.batch_no,
            "expected_generation": self.expected_generation,
            "reason": self.reason,
            "published_by": self.published_by,
            "group_ids": list(self.group_ids),
            "groups": [g.to_dict() for g in self.groups],
            "changes": [c.to_dict() for c in self.changes],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ReleaseBatchRequest":
        changes_raw = data.get("changes", ()) or ()
        if isinstance(changes_raw, Mapping):  # pragma: no cover - defensive
            changes_raw = list(changes_raw.values())
        groups_raw = data.get("groups", ()) or ()
        group_ids_raw = data.get("group_ids", ()) or ()
        if isinstance(group_ids_raw, str):
            group_ids_raw = [group_ids_raw]
        return cls(
            release_id=str(data.get("release_id", "") or ""),
            family=str(data.get("family", "") or ""),
            new_standard_id=str(data.get("new_standard_id", "") or ""),
            base_standard_id=str(data.get("base_standard_id", "") or ""),
            effective_from=str(data.get("effective_from", "") or ""),
            changes=tuple(ReleaseClause.from_dict(c) for c in changes_raw),
            group_ids=tuple(str(g) for g in group_ids_raw),
            groups=tuple(InspectionClauseGroup.from_dict(g) for g in groups_raw),
            batch_no=int(data.get("batch_no", 1) or 1),
            expected_generation=(
                int(data["expected_generation"]) if data.get("expected_generation") is not None else None
            ),
            reason=str(data.get("reason", "REGULATION_PARTIAL_REVISION") or ""),
            published_by=str(data.get("published_by", "") or ""),
        )


@dataclass(frozen=True)
class ReleaseRejection:
    """One structured gate rejection with diagnostic details."""

    code: str
    message: str
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"error_code": self.code, "message": self.message, "details": self.details}


@dataclass(frozen=True)
class GroupCheckResult:
    """Completeness result for one co-required inspection clause group."""

    group_id: str
    inspection_item: str
    required_clause_ids: tuple[str, ...]
    present_clause_ids: tuple[str, ...]
    missing_clause_ids: tuple[str, ...]
    complete: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "group_id": self.group_id,
            "inspection_item": self.inspection_item,
            "required_clause_ids": list(self.required_clause_ids),
            "present_clause_ids": list(self.present_clause_ids),
            "missing_clause_ids": list(self.missing_clause_ids),
            "complete": self.complete,
        }


@dataclass(frozen=True)
class ReleaseValidationReport:
    """Pure validation verdict for a batch against the current active snapshot."""

    valid: bool
    release_id: str
    family: str
    rejections: tuple[ReleaseRejection, ...] = ()
    warnings: tuple[str, ...] = ()
    group_checks: tuple[GroupCheckResult, ...] = ()
    change_counts: dict[str, int] = field(default_factory=dict)
    candidate_clause_count: int = 0
    citable_clause_count: int = 0
    preserved_clause_ids: tuple[str, ...] = ()
    revoked_clause_ids: tuple[str, ...] = ()
    candidate_generation: int = 0
    config_hash: str = ""

    @property
    def first_rejection(self) -> ReleaseRejection | None:
        return self.rejections[0] if self.rejections else None

    @property
    def rejection_codes(self) -> tuple[str, ...]:
        return tuple(r.code for r in self.rejections)

    def to_dict(self) -> dict[str, Any]:
        return {
            "valid": self.valid,
            "accepted": self.valid,
            "release_id": self.release_id,
            "family": self.family,
            "rejections": [r.to_dict() for r in self.rejections],
            "rejection_codes": list(self.rejection_codes),
            "warnings": list(self.warnings),
            "group_checks": [g.to_dict() for g in self.group_checks],
            "change_counts": self.change_counts,
            "candidate_clause_count": self.candidate_clause_count,
            "citable_clause_count": self.citable_clause_count,
            "preserved_clause_ids": list(self.preserved_clause_ids),
            "revoked_clause_ids": list(self.revoked_clause_ids),
            "candidate_generation": self.candidate_generation,
            "config_hash": self.config_hash,
        }


@dataclass(frozen=True)
class ReleaseSnapshot:
    """Immutable full-corpus snapshot produced by one successful (or baseline) release."""

    release_id: str
    generation: int
    config_hash: str
    published_at: str
    family: str
    standard_id: str
    base_standard_id: str | None
    effective_from: str
    batch_no: int
    reason: str
    clauses: tuple[ReleaseClause, ...]
    revoked_clauses: tuple[ReleaseClause, ...] = ()
    change_counts: dict[str, int] = field(default_factory=dict)
    parent_generation: int | None = None

    def clause_map(self) -> dict[str, ReleaseClause]:
        return {c.clause_id: c for c in self.clauses}

    def to_dict(self, include_clauses: bool = True) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "release_id": self.release_id,
            "generation": self.generation,
            "config_hash": self.config_hash,
            "published_at": self.published_at,
            "family": self.family,
            "standard_id": self.standard_id,
            "base_standard_id": self.base_standard_id,
            "effective_from": self.effective_from,
            "batch_no": self.batch_no,
            "reason": self.reason,
            "clause_count": len(self.clauses),
            "revoked_count": len(self.revoked_clauses),
            "change_counts": self.change_counts,
            "parent_generation": self.parent_generation,
        }
        if include_clauses:
            payload["clauses"] = [c.to_dict() for c in self.clauses]
            payload["revoked_clauses"] = [c.to_dict() for c in self.revoked_clauses]
        return payload


@dataclass(frozen=True)
class ReleaseSwitchInfo:
    """Evidence that keyword and semantic indexes switched together in one generation."""

    generation: int
    config_hash: str
    release_id: str
    keyword_index_generation: int
    semantic_index_generation: int
    switched_at: str
    corpus_clause_count: int
    keyword_surface: str = "bm25"
    semantic_surface: str = "feature_hashed_cosine_64"
    restart_required: bool = False
    callback_errors: tuple[str, ...] = ()

    @property
    def generations_equal(self) -> bool:
        """True when keyword and semantic indexes both switched to the published generation."""
        return self.keyword_index_generation == self.semantic_index_generation == self.generation

    def to_dict(self) -> dict[str, Any]:
        return {
            "generation": self.generation,
            "config_hash": self.config_hash,
            "release_id": self.release_id,
            "keyword_index_generation": self.keyword_index_generation,
            "semantic_index_generation": self.semantic_index_generation,
            "generations_equal": self.generations_equal,
            "switched_at": self.switched_at,
            "corpus_clause_count": self.corpus_clause_count,
            "keyword_surface": self.keyword_surface,
            "semantic_surface": self.semantic_surface,
            "restart_required": self.restart_required,
            "callback_errors": list(self.callback_errors),
        }


@dataclass(frozen=True)
class ReleasePublishResult:
    """Outcome of a publish attempt: either an accepted atomic switch or a rejected no-op."""

    accepted: bool
    status: str
    release_id: str
    report: ReleaseValidationReport
    generation: int | None = None
    config_hash: str | None = None
    snapshot: ReleaseSnapshot | None = None
    switch: ReleaseSwitchInfo | None = None

    @property
    def rejection_codes(self) -> tuple[str, ...]:
        return self.report.rejection_codes

    def to_dict(self) -> dict[str, Any]:
        return {
            "accepted": self.accepted,
            "status": self.status,
            "release_id": self.release_id,
            "generation": self.generation,
            "config_hash": self.config_hash,
            "report": self.report.to_dict(),
            "snapshot": self.snapshot.to_dict(include_clauses=False) if self.snapshot is not None else None,
            "switch": self.switch.to_dict() if self.switch is not None else None,
        }


@dataclass(frozen=True)
class ReleaseSearchHit:
    """One ranked clause hit from a version-bound release search view."""

    clause: ReleaseClause
    rank: int
    score: float
    keyword_score: float
    semantic_score: float
    matched_terms: tuple[str, ...]
    mode: str
    generation: int
    config_hash: str
    release_id: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "clause_id": self.clause.clause_id,
            "standard_id": self.clause.standard_id,
            "family": self.clause.family,
            "section_code": self.clause.section_code,
            "rank": self.rank,
            "score": round(self.score, 6),
            "keyword_bm25": round(self.keyword_score, 6),
            "semantic_cosine": round(self.semantic_score, 6),
            "matched_terms": list(self.matched_terms),
            "mode": self.mode,
            "generation": self.generation,
            "config_hash": self.config_hash,
            "release_id": self.release_id,
            "change_action": self.clause.action,
            "carried": self.clause.carried,
            "evidence_text": self.clause.text,
            "inspection_action": self.clause.inspection_action,
            "acceptance_metric": self.clause.acceptance_metric,
            "allowed_trades": list(self.clause.allowed_trades),
        }


@dataclass(frozen=True)
class ReleaseSearchResponse:
    """Search response bound to exactly one immutable snapshot generation."""

    mode: str
    query: str
    generation: int
    config_hash: str
    release_id: str
    hits: tuple[ReleaseSearchHit, ...]
    total_corpus: int
    family_filter: str | None = None
    keyword_generation: int = 0
    semantic_generation: int = 0

    @property
    def consistent_generation(self) -> bool:
        """All hits and both index surfaces reference the same snapshot generation."""
        if self.keyword_generation != self.generation or self.semantic_generation != self.generation:
            return False
        return all(h.generation == self.generation and h.config_hash == self.config_hash for h in self.hits)

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "query": self.query,
            "generation": self.generation,
            "config_hash": self.config_hash,
            "release_id": self.release_id,
            "family_filter": self.family_filter,
            "total_corpus": self.total_corpus,
            "keyword_generation": self.keyword_generation,
            "semantic_generation": self.semantic_generation,
            "consistent_generation": self.consistent_generation,
            "hit_count": len(self.hits),
            "hits": [h.to_dict() for h in self.hits],
        }


@dataclass(frozen=True)
class ReleaseVersionSummary:
    """Summary of one published (or baseline) release version for the version browser."""

    release_id: str
    generation: int
    config_hash: str
    published_at: str
    family: str
    standard_id: str
    effective_from: str
    batch_no: int
    clause_count: int
    change_counts: dict[str, int]
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "release_id": self.release_id,
            "generation": self.generation,
            "config_hash": self.config_hash,
            "published_at": self.published_at,
            "family": self.family,
            "standard_id": self.standard_id,
            "effective_from": self.effective_from,
            "batch_no": self.batch_no,
            "clause_count": self.clause_count,
            "change_counts": self.change_counts,
            "reason": self.reason,
        }


def replace_clause(clause: ReleaseClause, **changes: Any) -> ReleaseClause:
    """Convenience wrapper around ``dataclasses.replace`` for clause merge updates."""
    return replace(clause, **changes)
