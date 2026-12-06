"""End-to-end liquid-ammonia tank regulation partial-release scenario.

Demonstrates the complete business loop from the task narrative:

1. Old TSG-NH3-2019 text is live and citable for liquid-ammonia tank Q&A.
2. Empty / group-incomplete batches are rejected without touching the active generation;
   the original version remains queryable through both keyword and semantic search.
3. The ready B1 batch (complete pressure/tightness clause group) is published atomically;
   keyword + semantic indexes switch to generation 1 together; amended old wording leaves
   the active corpus but stays in the archived baseline; carried clauses survive.
4. The full M1..M7 ask pipeline (M4/M3/M5) cites the new TSG-NH3-2026 original text.
5. B2 publishes the safety/emergency group (including the previously missing clause),
   merging on top of B1 without losing the B1 amendment or any carried clause.
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

from boiler_inspect_rag.core import load_sample_corpus

from .integration import wire_release_to_engine
from .service import RegulationReleaseService, load_liquid_ammonia_fixture

PRESSURE_QUERY = "液氨储罐 PV-308 耐压试验压力系数和保压时间，气密性要求要一起看"
SAFETY_QUERY = "液氨储罐 PV-308 安全阀整定、紧急切断阀关闭时间与联锁动作试验"
INSPECTOR_ID = "INSP-4205"
TRADES = ["VESSEL_COMPREHENSIVE"]
AS_OF_DATE = "2026-12-06"

OLD_PRESSURE_PHRASE = "压力系数统一取1.25"
NEW_PRESSURE_PHRASE = "1.30倍"
NEW_HELIUM_PHRASE = "氦质谱检漏仪"
NEW_SAFETY_CLAUSE = "NH3-9.2.3"


def _hit_brief(resp: Any, limit: int = 5) -> list[dict[str, Any]]:
    return [
        {
            "rank": h.rank,
            "clause_id": h.clause.clause_id,
            "standard_id": h.clause.standard_id,
            "section_code": h.clause.section_code,
            "score": round(h.score, 4),
            "keyword_bm25": round(h.keyword_score, 4),
            "semantic_cosine": round(h.semantic_score, 4),
            "generation": h.generation,
            "change_action": h.clause.action,
            "text_head": h.clause.text[:48],
        }
        for h in resp.hits[:limit]
    ]


def _cited_standards(checklist: Any) -> list[str]:
    return sorted({step["standard_id"] if isinstance(step, dict) else step.standard_id for step in checklist.get("steps", [])})


def run_liquid_ammonia_release_scenario(db_path: str | Path | None = None) -> dict[str, Any]:
    """Run the full ammonia release drill; returns a structured, assertion-friendly report."""
    fixture = load_liquid_ammonia_fixture()
    batches = fixture["batches"]

    tmp_ctx: tempfile.TemporaryDirectory[str] | None = None
    if db_path is None:
        tmp_ctx = tempfile.TemporaryDirectory(prefix="nh3_release_")
        target_db: Path = Path(tmp_ctx.name) / "ammonia_release.db"
    else:
        target_db = Path(db_path)

    # Lazy import avoids a cli <-> scenario import cycle at module load.
    from boiler_inspect_rag.cli import BoilerInspectEngine

    sample_standards = load_sample_corpus().get("standards", [])
    initial_standards = list(sample_standards)
    existing_std_ids = {s["standard_id"] for s in initial_standards}
    for std in fixture["standards"]:
        if std["standard_id"] not in existing_std_ids:
            initial_standards.append(std)

    engine = BoilerInspectEngine(db_path=target_db, initial_standards=initial_standards)
    try:
        # --- M8 service seeded with the engine's whole M4 corpus + ammonia base clauses
        release = RegulationReleaseService(
            clauses=list(engine.clause_search.list_clauses())
            + [_to_clause(c) for c in fixture["base_clauses"]],
            groups=fixture.get("groups", []),
        )
        wire_release_to_engine(engine, release, fixture)
        # Make the ammonia base clauses immediately visible to the full M4 pipeline
        # (the publish listener only swaps corpora on later successful publishes).
        engine.clause_search.replace_corpus(release.active_clause_records())

        # Register the ammonia standard lifecycle in M3 for the pre-release ask.
        pre_standards = [r.to_dict() for r in engine.supersede_dag.list_standards()]
        for row in fixture["standards"]:
            if row["standard_id"] not in {s["standard_id"] for s in pre_standards}:
                pre_standards.append(dict(row))
        engine.supersede_dag.sync_epoch_state(
            epoch_config_hash="NH3-BASELINE-M3-HASH",
            epoch_revision=1,
            standards=pre_standards,
        )

        # ============ 1. Old version is live and citable ======================
        before_ask = engine.ask(
            inspector_id=INSPECTOR_ID,
            certified_trades=TRADES,
            query=PRESSURE_QUERY,
            session_id="SES-NH3-BEFORE",
            as_of_date=AS_OF_DATE,
            valid_until="2028-12-31",
            max_security_tier="INTERNAL_TECH",
        )
        before_checklist = before_ask["checklist"]
        before_cited = _cited_standards(before_checklist)

        kw_before = release.search_keyword(PRESSURE_QUERY, family="TSG-NH3", top_k=5)
        sem_before = release.search_semantic(PRESSURE_QUERY, family="TSG-NH3", top_k=5)
        old_831 = release.get_clause("NH3-8.3.1")
        old_text_present = bool(old_831 and OLD_PRESSURE_PHRASE in old_831.text)
        before_keyword_top = kw_before.hits[0].clause.clause_id if kw_before.hits else None
        before_semantic_top = sem_before.hits[0].clause.clause_id if sem_before.hits else None

        # ============ 2. Reject empty / incomplete batches; old stays queryable
        gen_before_reject = release.active_generation
        res_empty = release.publish_batch(batches["INVALID_EMPTY"])
        res_blank = release.publish_batch(batches["INVALID_WHITESPACE_ONLY"])
        res_incomplete = release.publish_batch(batches["INVALID_GROUP_INCOMPLETE"])
        gen_after_reject = release.active_generation

        kw_after_reject = release.search_keyword(PRESSURE_QUERY, family="TSG-NH3", top_k=3)
        old_still_queryable = (
            gen_after_reject == gen_before_reject == 0
            and kw_after_reject.hits
            and kw_after_reject.hits[0].clause.clause_id == "NH3-8.3.1"
            and OLD_PRESSURE_PHRASE in kw_after_reject.hits[0].clause.text
        )
        incomplete_report = res_incomplete.report
        incomplete_missing: list[str] = []
        for check in incomplete_report.group_checks:
            incomplete_missing.extend(check.missing_clause_ids)

        # ============ 3. Publish B1 (complete pressure group) ================
        b1 = release.publish_batch(batches["B1_PRESSURE_TIGHTNESS"])
        b1_report = b1.report
        switch_b1 = b1.switch.to_dict() if b1.switch else None

        # Align the full M6 WAL epoch broadcast with the M8 clause generation so the
        # engine's M3/M4/M7 hashes and the authoritative revision all move together.
        current_rev = engine.epoch_db.get_current_snapshot().revision
        m6_mut = engine.supersede_doc(
            old_standard_id="TSG-NH3-2019",
            new_standard_id="TSG-NH3-2026",
            expected_revision=current_rev,
            effective_from="2026-12-01",
            reason="液氨储罐规程2026局部修订B1批次生效",
            new_family="TSG-NH3",
            new_version="2026",
            new_title="液氨储罐安全技术规程（2026年局部修订第1号修改单）",
        )
        # Re-push the M8 snapshot into M4 bound to the M6 epoch hash/revision.
        engine.clause_search.replace_corpus(
            release.active_clause_records(),
            config_hash=m6_mut.new_config_hash,
            revision=m6_mut.new_revision,
        )

        kw_b1 = release.search_keyword(PRESSURE_QUERY, family="TSG-NH3", top_k=5)
        sem_b1 = release.search_semantic(PRESSURE_QUERY, family="TSG-NH3", top_k=5)
        hybrid_b1 = release.search_hybrid(PRESSURE_QUERY, family="TSG-NH3", top_k=5)

        new_831 = release.get_clause("NH3-8.3.1")
        new_832 = release.get_clause("NH3-8.3.2")
        carried_912 = release.get_clause("NH3-9.1.2")
        base_ids = {c["clause_id"] for c in fixture["base_clauses"]}
        active_ids_b1 = {c.clause_id for c in release.active_clauses()}
        carried_preserved_b1 = sorted(base_ids & active_ids_b1)

        active_text_blob_b1 = "\n".join(c.text for c in release.active_clauses() if c.family == "TSG-NH3")
        old_phrase_active_b1 = OLD_PRESSURE_PHRASE in active_text_blob_b1
        new_phrase_active_b1 = bool(new_831 and NEW_PRESSURE_PHRASE in new_831.text)
        helium_phrase_active = bool(new_832 and NEW_HELIUM_PHRASE in new_832.text)
        baseline_831_archive = release.get_clause("NH3-8.3.1", release_id="BASELINE")
        old_text_archived = bool(baseline_831_archive and OLD_PRESSURE_PHRASE in baseline_831_archive.text)
        baseline_search = release.search_keyword(PRESSURE_QUERY, family="TSG-NH3", release_id="BASELINE", top_k=3)
        old_version_searchable = bool(
            baseline_search.hits
            and baseline_search.hits[0].clause.clause_id == "NH3-8.3.1"
            and OLD_PRESSURE_PHRASE in baseline_search.hits[0].clause.text
        )

        no_old_standard_active = all(
            h.clause.standard_id != "TSG-NH3-2019"
            for resp in (kw_b1, sem_b1, hybrid_b1)
            for h in resp.hits
        )
        single_generation_b1 = kw_b1.consistent_generation and sem_b1.consistent_generation and hybrid_b1.consistent_generation
        dual_switch_equal_b1 = (
            kw_b1.generation == sem_b1.generation == hybrid_b1.generation == b1.generation == 1
            and kw_b1.config_hash == sem_b1.config_hash == b1.config_hash
        )

        # ============ 4. Full Q&A pipeline after B1 cites new text ==========
        after_b1_ask = engine.ask(
            inspector_id=INSPECTOR_ID,
            certified_trades=TRADES,
            query=PRESSURE_QUERY,
            session_id="SES-NH3-AFTER-B1",
            as_of_date=AS_OF_DATE,
            valid_until="2028-12-31",
            max_security_tier="INTERNAL_TECH",
        )
        after_b1_checklist = after_b1_ask["checklist"]
        after_b1_cited = _cited_standards(after_b1_checklist)
        after_b1_quote_blob = "\n".join(
            s["evidence_quote"] if isinstance(s, dict) else s.evidence_quote
            for s in after_b1_checklist.get("steps", [])
        )
        engine_new_text_cited = NEW_PRESSURE_PHRASE in after_b1_quote_blob or NEW_HELIUM_PHRASE in after_b1_quote_blob

        # ============ 5. Publish B2 safety group (incremental merge) =========
        b2 = release.publish_batch(batches["B2_SAFETY_EMERGENCY"])
        switch_b2 = b2.switch.to_dict() if b2.switch else None
        kw_b2 = release.search_keyword(SAFETY_QUERY, family="TSG-NH3", top_k=5)
        sem_b2 = release.search_semantic(SAFETY_QUERY, family="TSG-NH3", top_k=5)

        new_923 = release.get_clause(NEW_SAFETY_CLAUSE)
        new_921 = release.get_clause("NH3-9.2.1")
        b1_amendment_survives_b2 = bool(release.get_clause("NH3-8.3.1") and NEW_PRESSURE_PHRASE in release.get_clause("NH3-8.3.1").text)  # type: ignore[union-attr]
        carried_922_text = release.get_clause("NH3-9.2.2")
        carried_922_ok = bool(carried_922_text and "关闭时间不得大于10s" in carried_922_text.text)
        nh3_ids_after_b2 = {c.clause_id for c in release.active_clauses() if c.family == "TSG-NH3"}
        group_safety_complete = all(cid in nh3_ids_after_b2 for cid in fixture["groups"][1]["required_clause_ids"])
        single_generation_b2 = kw_b2.consistent_generation and sem_b2.consistent_generation and b2.generation == 2

        after_b2_ask = engine.ask(
            inspector_id=INSPECTOR_ID,
            certified_trades=TRADES,
            query=SAFETY_QUERY,
            session_id="SES-NH3-AFTER-B2",
            as_of_date=AS_OF_DATE,
            valid_until="2028-12-31",
            max_security_tier="INTERNAL_TECH",
        )
        after_b2_checklist = after_b2_ask["checklist"]
        after_b2_cited = _cited_standards(after_b2_checklist)

        versions = [v.to_dict() for v in release.list_versions(family="TSG-NH3")]
        health = engine.health_state()
        ledger_path = target_db.parent / "ammonia_release_ledger.json"
        release.export_ledger(ledger_path)

        invariants = {
            "empty_batch_rejected": (not res_empty.accepted) and "ERR_RELEASE_NO_CITABLE_CLAUSES" in res_empty.rejection_codes,
            "whitespace_batch_rejected": (not res_blank.accepted) and "ERR_RELEASE_NO_CITABLE_CLAUSES" in res_blank.rejection_codes,
            "incomplete_group_rejected": (not res_incomplete.accepted)
            and "ERR_RELEASE_CO_REQUIRED_GROUP_INCOMPLETE" in res_incomplete.rejection_codes,
            "incomplete_group_missing_clause": NEW_SAFETY_CLAUSE in incomplete_missing,
            "rejected_publish_does_not_switch_generation": gen_after_reject == gen_before_reject == 0,
            "old_version_queryable_after_rejection": old_still_queryable,
            "b1__published": b1.accepted and b1.generation == 1,
            "b1_group_checks_complete": all(c.complete for c in b1_report.group_checks),
            "keyword_semantic_switch_together_b1": dual_switch_equal_b1,
            "all_b1_hits_single_generation": single_generation_b1,
            "no_old_standard_in_active_results": no_old_standard_active,
            "amended_old_text_removed_from_active": not old_phrase_active_b1,
            "amended_new_text_citable": new_phrase_active_b1 and helium_phrase_active,
            "carried_clauses_preserved_b1": len(carried_preserved_b1) == len(base_ids),
            "explicit_carried_text_unchanged": bool(carried_912 and OLD_PRESSURE_PHRASE not in carried_912.text and "肥皂水" in carried_912.text),
            "old_text_archived_and_queryable": old_text_archived and old_version_searchable,
            "engine_ask_before_release_cites_old": before_checklist.get("status") == "VERIFIED" and "TSG-NH3-2019" in before_cited and "TSG-NH3-2026" not in before_cited,
            "engine_ask_after_b1_verified_cites_new": after_b1_checklist.get("status") == "VERIFIED" and "TSG-NH3-2026" in after_b1_cited and "TSG-NH3-2019" not in after_b1_cited and engine_new_text_cited,
            "b2_published": b2.accepted and b2.generation == 2,
            "b2_safety_group_complete": group_safety_complete,
            "b2_added_clause_citable": bool(new_923 and new_923.citable and "故障安全" in new_923.text),
            "b1_amendment_survives_b2_merge": b1_amendment_survives_b2,
            "carried_safety_clause_preserved_b2": carried_922_ok,
            "keyword_semantic_switch_together_b2": single_generation_b2,
            "engine_ask_after_b2_verified": after_b2_checklist.get("status") == "VERIFIED" and "TSG-NH3-2026" in after_b2_cited,
            "no_restart_atomic_switch": switch_b1 is not None and switch_b1["restart_required"] is False and switch_b1["generations_equal"] and switch_b2 is not None and switch_b2["generations_equal"],
            "ledger_exported": ledger_path.exists(),
        }
        all_ok = all(invariants.values())

        return {
            "mode": "liquid_ammonia_release",
            "status": "OK" if all_ok else "INVARIANT_FAILED",
            "all_invariants_passed": all_ok,
            "as_of_date": AS_OF_DATE,
            "scenario": fixture.get("scenario"),
            "before_release": {
                "ask_checklist_status": before_checklist.get("status"),
                "cited_standards": before_cited,
                "keyword_top": _hit_brief(kw_before, 3),
                "semantic_top": _hit_brief(sem_before, 3),
                "keyword_top_clause": before_keyword_top,
                "semantic_top_clause": before_semantic_top,
                "old_831_text_has_old_coefficient": old_text_present,
                "search_generation": kw_before.generation,
            },
            "rejected_batches": {
                "empty": res_empty.to_dict(),
                "whitespace_only": res_blank.to_dict(),
                "group_incomplete": res_incomplete.to_dict(),
                "generation_before": gen_before_reject,
                "generation_after": gen_after_reject,
                "old_version_still_queryable": old_still_queryable,
                "incomplete_missing_clause_ids": incomplete_missing,
            },
            "publish_b1": {
                "result": b1.to_dict(),
                "switch": switch_b1,
                "keyword_top": _hit_brief(kw_b1),
                "semantic_top": _hit_brief(sem_b1),
                "hybrid_top": _hit_brief(hybrid_b1),
                "carried_preserved_clause_ids": carried_preserved_b1,
                "active_nh3_standard_ids": sorted({c.standard_id for c in release.active_clauses() if c.family == "TSG-NH3"}),
                "old_phrase_still_in_active": old_phrase_active_b1,
                "new_pressure_phrase_present": new_phrase_active_b1,
                "helium_phrase_present": helium_phrase_active,
                "baseline_archive_has_old_text": old_text_archived,
                "baseline_search_top": _hit_brief(baseline_search, 3),
            },
            "engine_after_b1": {
                "checklist_status": after_b1_checklist.get("status"),
                "reason_code": after_b1_checklist.get("reason_code"),
                "cited_standards": after_b1_cited,
                "zero_revoked_citations": after_b1_checklist.get("zero_revoked_citations"),
                "zero_unauthorized_citations": after_b1_checklist.get("zero_unauthorized_citations"),
                "new_original_text_quoted": engine_new_text_cited,
                "epoch_revision": after_b1_ask.get("epoch_revision"),
                "config_hash": after_b1_ask.get("config_hash"),
                "search_epoch_hash": after_b1_ask["search_response"]["epoch_config_hash"],
                "search_epoch_revision": after_b1_ask["search_response"]["epoch_revision"],
                "steps": [
                    {
                        "clause_id": s["clause_id"] if isinstance(s, dict) else s.clause_id,
                        "standard_id": s["standard_id"] if isinstance(s, dict) else s.standard_id,
                        "evidence_quote": s["evidence_quote"] if isinstance(s, dict) else s.evidence_quote,
                    }
                    for s in after_b1_checklist.get("steps", [])
                ],
            },
            "publish_b2": {
                "result": b2.to_dict(),
                "switch": switch_b2,
                "keyword_top": _hit_brief(kw_b2),
                "semantic_top": _hit_brief(sem_b2),
                "new_group_clause_present": new_923 is not None,
                "safety_group_complete": group_safety_complete,
                "b1_amendment_survives": b1_amendment_survives_b2,
            },
            "engine_after_b2": {
                "checklist_status": after_b2_checklist.get("status"),
                "cited_standards": after_b2_cited,
                "zero_revoked_citations": after_b2_checklist.get("zero_revoked_citations"),
                "steps": [
                    {
                        "clause_id": s["clause_id"] if isinstance(s, dict) else s.clause_id,
                        "standard_id": s["standard_id"] if isinstance(s, dict) else s.standard_id,
                    }
                    for s in after_b2_checklist.get("steps", [])
                ],
            },
            "versions": versions,
            "ledger_path": str(ledger_path),
            "health": health,
            "invariants": invariants,
        }
    finally:
        engine.close()
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


def _to_clause(row: dict[str, Any]) -> Any:
    from .contracts import ReleaseClause

    return ReleaseClause.from_dict(row)


# Likely reference-style aliases for behavioral callers.
run_ammonia_tank_release_demo = run_liquid_ammonia_release_scenario
run_ammonia_release_demo = run_liquid_ammonia_release_scenario
run_liquid_ammonia_tank_release = run_liquid_ammonia_release_scenario
