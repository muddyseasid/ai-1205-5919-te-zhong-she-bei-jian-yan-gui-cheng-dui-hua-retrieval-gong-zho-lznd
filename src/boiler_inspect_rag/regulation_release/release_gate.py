"""Pure release gate: snapshot merge, citable-clause checks, and co-required group validation.

The gate is intentionally side-effect free: ``evaluate_release`` builds the candidate
next snapshot and a structured report. The service only commits the candidate when the
report is valid, which makes rejected publications atomic no-ops (the old snapshot and
its search indexes stay live).
"""

from __future__ import annotations

from datetime import date
from dataclasses import replace
from typing import Mapping

from boiler_inspect_rag.core import compute_canonical_hash

from .contracts import (
    ACTION_ADDED,
    ACTION_AMENDED,
    ACTION_CARRIED_OVER,
    ACTION_REVOKED,
    ERR_RELEASE_CARRIED_CLAUSE_DROPPED,
    ERR_RELEASE_CARRIED_TEXT_MISMATCH,
    ERR_RELEASE_CLAUSE_NOT_FOUND,
    ERR_RELEASE_DUPLICATE_CHANGE,
    ERR_RELEASE_GROUP_INCOMPLETE,
    ERR_RELEASE_INVALID_EFFECTIVE_DATE,
    ERR_RELEASE_INVALID_REQUEST,
    ERR_RELEASE_NO_CITABLE_CLAUSES,
    ERR_RELEASE_OLD_TEXT_NOT_REVOKED,
    ERR_RELEASE_UNKNOWN_ACTION,
    ERR_RELEASE_UNKNOWN_GROUP,
    ERR_STALE_RELEASE_GENERATION,
    GroupCheckResult,
    ReleaseBatchRequest,
    ReleaseClause,
    ReleaseRejection,
    ReleaseSnapshot,
    ReleaseValidationReport,
    normalize_action,
)


def is_valid_iso_date(value: str) -> bool:
    try:
        date.fromisoformat(str(value))
        return True
    except (TypeError, ValueError):
        return False


def family_matches(clause: ReleaseClause, family: str, standard_ids: tuple[str, ...]) -> bool:
    """Return True when a clause belongs to the batch's regulation family."""
    if family and clause.family == family:
        return True
    return any(clause.standard_id == sid or clause.standard_id.startswith(f"{sid}-") for sid in standard_ids if sid)


def build_candidate_snapshot(
    req: ReleaseBatchRequest,
    current: ReleaseSnapshot | None,
    published_at: str = "",
) -> ReleaseSnapshot:
    """Merge the batch changes onto the current snapshot.

    Merge semantics (the anti-deletion guarantee for partial revisions):

    * ``ADDED`` / ``AMENDED`` upsert the clause (same ``clause_id`` replacement atomically
      retires the previous original text from the active corpus);
    * ``CARRIED_OVER`` keeps the unchanged text (inheriting the prior text when the draft
      omits it) and the clause is re-attributed to the new consolidated standard;
    * ``REVOKED`` removes the clause from the active corpus and files it in ``revoked``;
    * every untouched clause of the family is implicitly carried forward — it is never
      dropped just because the batch manuscript did not list it.
    """
    prev_clauses = tuple(current.clauses) if current is not None else ()
    merged: dict[str, ReleaseClause] = {c.clause_id: c for c in prev_clauses}
    revoked: dict[str, ReleaseClause] = {}
    change_counts: dict[str, int] = {
        ACTION_ADDED: 0,
        ACTION_AMENDED: 0,
        ACTION_CARRIED_OVER: 0,
        ACTION_REVOKED: 0,
    }
    changed_ids: set[str] = set()

    for change in req.changes:
        action = normalize_action(change.action) or str(change.action or "").upper()
        if action in change_counts:
            change_counts[action] += 1
        changed_ids.add(change.clause_id)
        existing = merged.get(change.clause_id)

        if action == ACTION_REVOKED:
            source = existing or change
            revoked[change.clause_id] = ReleaseClause(
                clause_id=change.clause_id,
                text=change.text or (existing.text if existing else ""),
                standard_id=change.standard_id or (existing.standard_id if existing else req.base_standard_id),
                family=change.family or (existing.family if existing else req.family),
                section_code=change.section_code or (existing.section_code if existing else ""),
                equipment_types=change.equipment_types or (existing.equipment_types if existing else ()),
                allowed_trades=change.allowed_trades or (existing.allowed_trades if existing else ()),
                security_tier=change.security_tier or (existing.security_tier if existing else "INTERNAL_TECH"),
                pressure_min_mpa=change.pressure_min_mpa if change.pressure_min_mpa != 0.0 else (
                    existing.pressure_min_mpa if existing else 0.0
                ),
                pressure_max_mpa=change.pressure_max_mpa if change.pressure_max_mpa != 100.0 else (
                    existing.pressure_max_mpa if existing else 100.0
                ),
                inspection_action=change.inspection_action or (existing.inspection_action if existing else ""),
                acceptance_metric=change.acceptance_metric or (existing.acceptance_metric if existing else ""),
                action=ACTION_REVOKED,
                clause_revision=existing.clause_revision if existing else change.clause_revision,
                source_standard_id=existing.standard_id if existing else req.base_standard_id,
                release_id=req.release_id,
            )
            merged.pop(change.clause_id, None)
            continue

        if action == ACTION_CARRIED_OVER:
            inherited_text = existing.text if existing is not None else ""
            record = ReleaseClause(
                clause_id=change.clause_id,
                text=change.text if change.text.strip() else inherited_text,
                standard_id=req.new_standard_id,
                family=req.family or (existing.family if existing else change.family),
                section_code=change.section_code or (existing.section_code if existing else ""),
                equipment_types=change.equipment_types or (existing.equipment_types if existing else ()),
                allowed_trades=change.allowed_trades or (existing.allowed_trades if existing else ()),
                security_tier=change.security_tier or (existing.security_tier if existing else "INTERNAL_TECH"),
                pressure_min_mpa=change.pressure_min_mpa or (existing.pressure_min_mpa if existing else 0.0),
                pressure_max_mpa=(
                    change.pressure_max_mpa
                    if change.pressure_max_mpa != 100.0
                    else (existing.pressure_max_mpa if existing else 100.0)
                ),
                inspection_action=change.inspection_action or (existing.inspection_action if existing else ""),
                acceptance_metric=change.acceptance_metric or (existing.acceptance_metric if existing else ""),
                action=ACTION_CARRIED_OVER,
                clause_revision=existing.clause_revision if existing else change.clause_revision,
                source_standard_id=existing.standard_id if existing else (change.source_standard_id or req.base_standard_id),
                replaces_clause_id=change.replaces_clause_id,
                carried=True,
                release_id=req.release_id,
            )
        elif action == ACTION_AMENDED:
            record = ReleaseClause(
                clause_id=change.clause_id,
                text=change.text,
                standard_id=req.new_standard_id,
                family=req.family or change.family,
                section_code=change.section_code,
                equipment_types=change.equipment_types,
                allowed_trades=change.allowed_trades,
                security_tier=change.security_tier,
                pressure_min_mpa=change.pressure_min_mpa,
                pressure_max_mpa=change.pressure_max_mpa,
                inspection_action=change.inspection_action,
                acceptance_metric=change.acceptance_metric,
                action=ACTION_AMENDED,
                clause_revision=(existing.clause_revision + 1 if existing is not None else change.clause_revision),
                source_standard_id=existing.standard_id if existing is not None else req.base_standard_id,
                replaces_clause_id=change.replaces_clause_id or change.clause_id,
                carried=False,
                release_id=req.release_id,
            )
        else:  # ADDED (and any non-revoke upsert)
            record = ReleaseClause(
                clause_id=change.clause_id,
                text=change.text,
                standard_id=req.new_standard_id or change.standard_id,
                family=req.family or change.family,
                section_code=change.section_code,
                equipment_types=change.equipment_types,
                allowed_trades=change.allowed_trades,
                security_tier=change.security_tier,
                pressure_min_mpa=change.pressure_min_mpa,
                pressure_max_mpa=change.pressure_max_mpa,
                inspection_action=change.inspection_action,
                acceptance_metric=change.acceptance_metric,
                action=ACTION_ADDED,
                clause_revision=change.clause_revision,
                source_standard_id=change.source_standard_id,
                replaces_clause_id=change.replaces_clause_id,
                carried=False,
                release_id=req.release_id,
            )
        merged[change.clause_id] = record

    # Implicit carry-forward + consolidation of untouched family clauses under the
    # new revised standard id (the revised consolidated text still contains them).
    standard_aliases = (req.base_standard_id, req.new_standard_id)
    for cid, clause in list(merged.items()):
        if cid in changed_ids:
            continue
        if family_matches(clause, req.family, standard_aliases) and clause.standard_id != req.new_standard_id:
            merged[cid] = replace(
                clause,
                standard_id=req.new_standard_id,
                family=req.family or clause.family,
                carried=True if clause.action in ("", ACTION_CARRIED_OVER) else clause.carried,
            )

    clauses = tuple(sorted(merged.values(), key=lambda c: c.clause_id))
    revoked_clauses = tuple(sorted(revoked.values(), key=lambda c: c.clause_id))
    generation = (current.generation + 1) if current is not None else 1
    parent_generation = current.generation if current is not None else None
    hash_payload = {
        "release_id": req.release_id,
        "generation": generation,
        "family": req.family,
        "new_standard_id": req.new_standard_id,
        "effective_from": req.effective_from,
        "clauses": [c.to_dict() for c in clauses],
        "revoked": [c.to_dict() for c in revoked_clauses],
    }
    config_hash = compute_canonical_hash(hash_payload)
    return ReleaseSnapshot(
        release_id=req.release_id,
        generation=generation,
        config_hash=config_hash,
        published_at=published_at,
        family=req.family,
        standard_id=req.new_standard_id,
        base_standard_id=req.base_standard_id,
        effective_from=req.effective_from,
        batch_no=req.batch_no,
        reason=req.reason,
        clauses=clauses,
        revoked_clauses=revoked_clauses,
        change_counts=change_counts,
        parent_generation=parent_generation,
    )


def evaluate_release(
    req: ReleaseBatchRequest,
    current: ReleaseSnapshot | None,
    groups_by_id: Mapping[str, Any] | None = None,
) -> tuple[ReleaseValidationReport, ReleaseSnapshot]:
    """Validate a batch against the current active snapshot; return report + candidate."""
    groups_by_id = dict(groups_by_id or {})
    rejections: list[ReleaseRejection] = []
    warnings: list[str] = []

    def reject(code: str, message: str, details: dict | None = None) -> None:
        rejections.append(ReleaseRejection(code=code, message=message, details=details or {}))

    # --- 1. Request structure -------------------------------------------------
    for field_name, value in (
        ("release_id", req.release_id),
        ("family", req.family),
        ("new_standard_id", req.new_standard_id),
        ("base_standard_id", req.base_standard_id),
        ("effective_from", req.effective_from),
    ):
        if not str(value or "").strip():
            reject(
                ERR_RELEASE_INVALID_REQUEST,
                f"发布请求缺少必填字段 '{field_name}'",
                {"field": field_name},
            )
    if req.effective_from and not is_valid_iso_date(req.effective_from):
        reject(
            ERR_RELEASE_INVALID_EFFECTIVE_DATE,
            f"生效日期必须是 YYYY-MM-DD，收到 '{req.effective_from}'",
            {"effective_from": req.effective_from},
        )
    if req.expected_generation is not None and current is not None and req.expected_generation != current.generation:
        reject(
            ERR_STALE_RELEASE_GENERATION,
            f"批次基于世代 {req.expected_generation}，当前活跃世代为 {current.generation}，请刷新后重试",
            {
                "expected_generation": req.expected_generation,
                "current_generation": current.generation,
            },
        )

    # --- 2. Change action / duplicate checks ----------------------------------
    seen_change_ids: set[str] = set()
    normalized_actions: dict[str, str] = {}
    for change in req.changes:
        action = normalize_action(change.action)
        normalized_actions[change.clause_id] = action
        if not action:
            reject(
                ERR_RELEASE_UNKNOWN_ACTION,
                f"条文 {change.clause_id} 的变更类型 '{change.action}' 不受支持",
                {"clause_id": change.clause_id, "action": change.action},
            )
        if change.clause_id in seen_change_ids:
            reject(
                ERR_RELEASE_DUPLICATE_CHANGE,
                f"同一批次内条文 {change.clause_id} 出现多次变更",
                {"clause_id": change.clause_id},
            )
        seen_change_ids.add(change.clause_id)

    # --- 3. At least one citable new/current original text --------------------
    citable_content_changes = [
        ch
        for ch in req.changes
        if normalized_actions.get(ch.clause_id) in (ACTION_ADDED, ACTION_AMENDED, ACTION_CARRIED_OVER)
        and ch.text.strip()
    ]
    if not citable_content_changes:
        reject(
            ERR_RELEASE_NO_CITABLE_CLAUSES,
            "批次没有任何带非空原文的可引用条文（空稿件或仅废止操作），拒绝发布；现行版本仍可查询",
            {"change_count": len(req.changes)},
        )

    # Build the candidate merge even if some structural problems exist; the report
    # drives the commit decision and the candidate is discarded on rejection.
    candidate = build_candidate_snapshot(req, current)
    candidate_map = candidate.clause_map()
    current_map = current.clause_map() if current is not None else {}
    citable_candidate = [c for c in candidate.clauses if c.citable]
    if not citable_candidate:
        reject(
            ERR_RELEASE_NO_CITABLE_CLAUSES,
            "合并后的候选规程快照没有任何可引用条文，拒绝发布",
            {"candidate_clause_count": len(candidate.clauses)},
        )

    revoked_ids = {ch.clause_id for ch in req.changes if normalized_actions.get(ch.clause_id) == ACTION_REVOKED}

    # --- 4. Per-change semantic rules -----------------------------------------
    for change in req.changes:
        action = normalized_actions.get(change.clause_id, "")
        existing = current_map.get(change.clause_id)

        if action == ACTION_AMENDED:
            if existing is None and change.clause_id not in candidate_map:
                reject(
                    ERR_RELEASE_CLAUSE_NOT_FOUND,
                    f"修订条文 {change.clause_id} 在现行版本中不存在，无法局部修订",
                    {"clause_id": change.clause_id},
                )
            old_ref = change.replaces_clause_id or change.clause_id
            if old_ref != change.clause_id and old_ref in current_map and old_ref not in revoked_ids:
                reject(
                    ERR_RELEASE_OLD_TEXT_NOT_REVOKED,
                    f"修订以新条文 {change.clause_id} 替代 {old_ref}，但同批次未废止旧条文，"
                    "旧原文可能继续被问答引用",
                    {"new_clause_id": change.clause_id, "old_clause_id": old_ref},
                )

        if action == ACTION_CARRIED_OVER:
            if existing is not None and change.text.strip() and change.text.strip() != existing.text.strip():
                reject(
                    ERR_RELEASE_CARRIED_TEXT_MISMATCH,
                    f"条文 {change.clause_id} 标记为沿用，但提交原文与现行原文不一致；"
                    "若内容已修改应改用 AMENDED，避免误改沿用条文",
                    {
                        "clause_id": change.clause_id,
                        "current_text_sha": compute_canonical_hash(existing.text),
                        "draft_text_sha": compute_canonical_hash(change.text),
                    },
                )
            if existing is None and not change.text.strip():
                reject(
                    ERR_RELEASE_CLAUSE_NOT_FOUND,
                    f"沿用条文 {change.clause_id} 在现行版本中不存在且未提供原文",
                    {"clause_id": change.clause_id},
                )

    # --- 5. Anti-deletion: family clauses may only disappear via explicit REVOKE
    family_aliases = (req.base_standard_id, req.new_standard_id)
    preserved_ids: list[str] = []
    for cid, clause in current_map.items():
        if not family_matches(clause, req.family, family_aliases):
            continue
        if cid in candidate_map:
            preserved_ids.append(cid)
        elif cid in revoked_ids:
            continue
        else:
            reject(
                ERR_RELEASE_CARRIED_CLAUSE_DROPPED,
                f"局部修订合并后沿用条文 {cid}（{clause.section_code}）被误删；"
                "未在本批次显式废止的条文必须继续保留",
                {"clause_id": cid, "section_code": clause.section_code},
            )
    preserved_ids.extend(cid for cid in candidate_map if cid not in current_map)
    preserved_ids = tuple(sorted(set(preserved_ids)))

    # --- 6. Co-required inspection clause groups -----------------------------
    inline_groups = {g.group_id: g for g in req.groups}
    scope_ids: list[str] = []
    for gid in [*req.group_ids, *(g.group_id for g in req.groups)]:
        if gid not in scope_ids:
            scope_ids.append(gid)
    # Automatic scope: any group containing a clause touched by this batch is checked,
    # even if the caller only named the batch without declaring the group.
    touched_ids = {ch.clause_id for ch in req.changes}
    for gid, group in groups_by_id.items():
        if set(group.required_clause_ids) & touched_ids and gid not in scope_ids:
            scope_ids.append(gid)

    group_checks: list[GroupCheckResult] = []
    for gid in scope_ids:
        group = inline_groups.get(gid) or groups_by_id.get(gid)
        if group is None:
            reject(
                ERR_RELEASE_UNKNOWN_GROUP,
                f"批次引用了未注册的检查项条文组 '{gid}'",
                {"group_id": gid},
            )
            group_checks.append(
                GroupCheckResult(gid, "", (), (), (), False)
            )
            continue
        required = tuple(group.required_clause_ids)
        present = tuple(rid for rid in required if rid in candidate_map and candidate_map[rid].citable)
        missing = tuple(rid for rid in required if rid not in candidate_map or not candidate_map[rid].citable)
        check = GroupCheckResult(
            group_id=gid,
            inspection_item=group.inspection_item,
            required_clause_ids=required,
            present_clause_ids=present,
            missing_clause_ids=missing,
            complete=not missing,
        )
        group_checks.append(check)
        if missing:
            reject(
                ERR_RELEASE_GROUP_INCOMPLETE,
                f"检查项「{group.inspection_item}」的同组必看条文不完整，缺少/不可引用：{', '.join(missing)}；"
                "本批次不得先于该条文组完整发布",
                {
                    "group_id": gid,
                    "inspection_item": group.inspection_item,
                    "required_clause_ids": list(required),
                    "missing_clause_ids": list(missing),
                },
            )

    if not req.groups and not req.group_ids and not touched_ids:
        warnings.append("批次未声明检查项条文组且不含条文变更")

    report = ReleaseValidationReport(
        valid=not rejections,
        release_id=req.release_id,
        family=req.family,
        rejections=tuple(rejections),
        warnings=tuple(warnings),
        group_checks=tuple(group_checks),
        change_counts=candidate.change_counts,
        candidate_clause_count=len(candidate.clauses),
        citable_clause_count=len(citable_candidate),
        preserved_clause_ids=preserved_ids,
        revoked_clause_ids=tuple(sorted(revoked_ids)),
        candidate_generation=candidate.generation,
        config_hash=candidate.config_hash,
    )
    return report, candidate
