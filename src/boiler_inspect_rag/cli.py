"""CLI entrypoints and seven-module orchestration engine for boiler_inspect_rag."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import Any, Sequence

from boiler_inspect_rag.boiler_doc_epoch_db import (
    BoilerDocEpochDbService,
    EpochMutationResult,
    EpochPublishRequest,
    EpochRollbackRequest,
)
from boiler_inspect_rag.boiler_rag_dossier import BoilerRagDossierService
from boiler_inspect_rag.core import (
    BoilerInspectError,
    ReleasePublishError,
    default_db_path,
    load_json_resource,
)
from boiler_inspect_rag.evidence_span_verifier import EvidenceSpanVerifierService
from boiler_inspect_rag.pressure_clause_search import (
    PressureClauseSearchService,
    decimal_reference_softmax,
    stable_softmax,
)
from boiler_inspect_rag.regulation_release import (
    RegulationReleaseService,
    ReleaseBatchRequest,
    load_liquid_ammonia_fixture,
    run_ammonia_release_demo,
    run_ammonia_tank_release_demo,
    run_liquid_ammonia_release_scenario,
    run_liquid_ammonia_tank_release,
)
from boiler_inspect_rag.regulation_release.integration import build_engine_release_service
from boiler_inspect_rag.standard_supersede_dag import (
    StandardEpochRecord,
    StandardSupersedeDagService,
)
from boiler_inspect_rag.trade_role_acl_gate import (
    InspectorCredential,
    TradeRoleAclGateService,
)
from boiler_inspect_rag.vessel_turn_resolver import VesselTurnResolverService


class BoilerInspectEngine:
    """Coordinate M1..M8 services without creating cyclic inter-module imports."""

    def __init__(
        self,
        db_path: str | Path | None = None,
        initial_standards: Sequence[dict[str, Any]] | None = None,
    ) -> None:
        resolved_db = Path(db_path) if db_path is not None else default_db_path()
        self.turn_resolver = VesselTurnResolverService()
        self.acl_gate = TradeRoleAclGateService()
        self.supersede_dag = StandardSupersedeDagService()
        self.clause_search = PressureClauseSearchService(supersede_service=self.supersede_dag)
        self.span_verifier = EvidenceSpanVerifierService()
        self.dossier_service = BoilerRagDossierService(db_path=resolved_db)
        self.epoch_db = BoilerDocEpochDbService(
            db_path=resolved_db,
            initial_standards=initial_standards,
            supersede_service=self.supersede_dag,
            search_service=self.clause_search,
            dossier_service=self.dossier_service,
        )
        self._release_service: RegulationReleaseService | None = None

    def close(self) -> None:
        self.epoch_db.close()
        self.dossier_service.close()

    def get_release_service(self) -> RegulationReleaseService:
        """Lazily create the M8 release service wired to this engine's M3/M4/M7."""
        if self._release_service is None:
            self._release_service = build_engine_release_service(self)
        return self._release_service

    def health_state(self) -> dict[str, Any]:
        snap = self.epoch_db.get_current_snapshot()
        state: dict[str, Any] = {
            "status": "ok",
            "service": "boiler-inspect-rag",
            "epoch_revision": snap.revision,
            "config_hash": snap.config_hash,
            "circuit_open": snap.circuit_open,
            "module_hashes": {
                "standard_supersede_dag": self.supersede_dag.epoch_config_hash,
                "pressure_clause_search": self.clause_search.epoch_config_hash,
                "boiler_rag_dossier": self.dossier_service.active_config_hash,
            },
        }
        if self._release_service is not None:
            state["release_generation"] = self._release_service.active_generation
            state["release_config_hash"] = self._release_service.active_config_hash
            state["release_id"] = self._release_service.active_release_id
        return state

    def ask(
        self,
        inspector_id: str,
        certified_trades: Sequence[str],
        query: str,
        history: Sequence[str] = (),
        session_id: str = "SES-RUNTIME",
        as_of_date: str = "2026-12-01",
        credential_status: str = "ACTIVE",
        valid_until: str = "2028-12-31",
        max_security_tier: str = "INTERNAL_TECH",
    ) -> dict[str, Any]:
        """Execute full M1 -> M2 -> M3/M4 -> M5 -> M7 RAG and checklist grounding pipeline."""
        snap = self.epoch_db.get_current_snapshot()
        if snap.circuit_open:
            # Ensure downstream states reflect open circuit
            self.supersede_dag.sync_epoch_state(snap.config_hash, snap.revision, snap.standards)
            self.clause_search.sync_epoch_hash(snap.config_hash, snap.revision)
            self.dossier_service.sync_epoch_hash(
                snap.config_hash, snap.revision, action="CIRCUIT_SYNC", detail="Circuit open", circuit_open=True
            )
            return {
                "status": "CIRCUIT_OPEN",
                "reason_code": "ERR_EPOCH_CIRCUIT_OPEN",
                "epoch_revision": snap.revision,
                "config_hash": snap.config_hash,
                "checklist": {"status": "CIRCUIT_OPEN", "steps": []},
            }

        turn_res = self.turn_resolver.resolve_turns(query, history=history)
        credential = InspectorCredential(
            inspector_id=inspector_id,
            certified_trades=tuple(certified_trades),
            credential_status=credential_status,
            valid_until=valid_until,
            max_security_tier=max_security_tier,
        )
        sec_metas = self.clause_search.export_security_metadata()
        acl_decision = self.acl_gate.filter_authorized_clauses(
            credential=credential,
            clauses=sec_metas,
            query_text=turn_res.rewritten_query,
            as_of_date=as_of_date,
        )
        search_resp = self.clause_search.search(
            turn_result=turn_res,
            acl_decision=acl_decision,
            as_of_date=as_of_date,
        )
        clause_lookup = {
            cid: clause
            for cid in acl_decision.authorized_clause_ids
            if (clause := self.clause_search.get_clause(cid)) is not None
        }
        checklist = self.span_verifier.build_and_verify(
            turn_result=turn_res,
            acl_decision=acl_decision,
            search_response=search_resp,
            supersede_service=self.supersede_dag,
            clause_lookup=clause_lookup,
            as_of_date=as_of_date,
        )
        dossier = self.dossier_service.record_inspection_dossier(
            session_id=session_id,
            inspector_id=inspector_id,
            as_of_date=as_of_date,
            turn_result=turn_res,
            acl_decision=acl_decision,
            search_response=search_resp,
            checklist_report=checklist,
        )
        return {
            "dossier_id": dossier.dossier_id,
            "session_id": session_id,
            "inspector_id": inspector_id,
            "as_of_date": as_of_date,
            "epoch_revision": snap.revision,
            "config_hash": snap.config_hash,
            "turn_resolution": turn_res.to_dict(),
            "acl_decision": acl_decision.to_dict(),
            "search_response": search_resp.to_dict(),
            "checklist": checklist.to_dict(),
        }

    def supersede_doc(
        self,
        old_standard_id: str,
        new_standard_id: str,
        expected_revision: int,
        effective_from: str = "2026-01-01",
        reason: str = "REGULATION_SUPERSEDED",
        new_title: str | None = None,
        new_family: str | None = None,
        new_version: str | None = None,
    ) -> EpochMutationResult:
        return self.epoch_db.supersede_standard(
            EpochPublishRequest(
                old_standard_id=old_standard_id,
                new_standard_id=new_standard_id,
                expected_revision=expected_revision,
                effective_from=effective_from,
                reason=reason,
                new_title=new_title,
                new_family=new_family,
                new_version=new_version,
            )
        )

    def publish_release_batch(
        self,
        request: dict[str, Any] | ReleaseBatchRequest,
        strict: bool = False,
    ) -> Any:
        """Publish an M8 clause release batch through the engine-wired release service."""
        service = self.get_release_service()
        if isinstance(request, ReleaseBatchRequest):
            return service.publish_batch(request, strict=strict)
        return service.publish_batch(ReleaseBatchRequest.from_dict(request), strict=strict)

    # Compatibility aliases for likely caller naming.
    def publish_regulation_release(
        self, request: dict[str, Any] | ReleaseBatchRequest, strict: bool = False
    ) -> Any:
        return self.publish_release_batch(request, strict=strict)

    def publish_clause_batch(
        self, request: dict[str, Any] | ReleaseBatchRequest, strict: bool = False
    ) -> Any:
        return self.publish_release_batch(request, strict=strict)

    def release_clause_batch(
        self, request: dict[str, Any] | ReleaseBatchRequest, strict: bool = False
    ) -> Any:
        return self.publish_release_batch(request, strict=strict)

    def rollback_doc(
        self,
        target_revision: int,
        expected_revision: int,
        reason: str = "ROLLBACK_TO_PRIOR_EPOCH",
    ) -> EpochMutationResult:
        return self.epoch_db.rollback_to_revision(
            EpochRollbackRequest(
                target_revision=target_revision,
                expected_revision=expected_revision,
                reason=reason,
            )
        )

    def release_search(
        self,
        query: str,
        mode: str = "hybrid",
        family: str | None = None,
        top_k: int = 5,
    ) -> dict[str, Any]:
        return self.get_release_service().search(query, mode=mode, family=family, top_k=top_k).to_dict()

    def recent_dossiers(self, limit: int = 20) -> list[dict[str, Any]]:
        return [entry.to_dict() for entry in self.dossier_service.list_recent_dossiers(limit=limit)]


def run_demo_scenario(db_path: Path | None = None) -> dict[str, Any]:
    """Run an end-to-end boiler/vessel inspection dialogue + standard supersession demo."""
    with tempfile.TemporaryDirectory() as tmpdir:
        target_db = db_path if db_path is not None else Path(tmpdir) / "demo_boiler.db"
        engine = BoilerInspectEngine(db_path=target_db)
        try:
            turns_data = load_json_resource("sample_data/inspector_turns.json")
            inspectors = {row["inspector_id"]: row for row in turns_data["inspectors"]}
            ses_boiler = turns_data["sessions"][0]
            insp_b = inspectors[ses_boiler["inspector_id"]]

            boiler_resp = engine.ask(
                inspector_id=insp_b["inspector_id"],
                certified_trades=insp_b["certified_trades"],
                query=ses_boiler["turns"][1],
                history=[ses_boiler["turns"][0]],
                session_id=ses_boiler["session_id"],
                as_of_date=ses_boiler["as_of_date"],
                valid_until=insp_b["valid_until"],
                max_security_tier=insp_b["max_security_tier"],
            )

            ses_vessel = turns_data["sessions"][1]
            insp_v = inspectors[ses_vessel["inspector_id"]]
            vessel_before = engine.ask(
                inspector_id=insp_v["inspector_id"],
                certified_trades=insp_v["certified_trades"],
                query=ses_vessel["turns"][1],
                history=[ses_vessel["turns"][0]],
                session_id=ses_vessel["session_id"],
                as_of_date=ses_vessel["as_of_date"],
                valid_until=insp_v["valid_until"],
                max_security_tier=insp_v["max_security_tier"],
            )

            rev_before = engine.epoch_db.get_current_snapshot().revision
            mut = engine.supersede_doc(
                old_standard_id="TSG-21-2016",
                new_standard_id="TSG-21-2024",
                expected_revision=rev_before,
                effective_from="2026-01-01",
                reason="TSG 21 修订版正式生效",
            )
            vessel_after = engine.ask(
                inspector_id=insp_v["inspector_id"],
                certified_trades=insp_v["certified_trades"],
                query=ses_vessel["turns"][1],
                history=[ses_vessel["turns"][0]],
                session_id=ses_vessel["session_id"],
                as_of_date=ses_vessel["as_of_date"],
                valid_until=insp_v["valid_until"],
                max_security_tier=insp_v["max_security_tier"],
            )

            export_path = Path(tmpdir) / "demo_dossier_snapshot.json"
            export_summary = engine.dossier_service.export_snapshot(export_path)
            return {
                "mode": "demo",
                "status": "OK",
                "boiler_checklist": boiler_resp["checklist"],
                "vessel_before_supersede": {
                    "epoch_revision": vessel_before["epoch_revision"],
                    "config_hash": vessel_before["config_hash"],
                    "cited_standards": [s["standard_id"] for s in vessel_before["checklist"]["steps"]],
                },
                "supersede_mutation": {
                    "previous_revision": mut.previous_revision,
                    "new_revision": mut.new_revision,
                    "new_config_hash": mut.new_config_hash,
                    "propagated_modules": list(mut.propagated_modules),
                },
                "vessel_after_supersede": {
                    "epoch_revision": vessel_after["epoch_revision"],
                    "config_hash": vessel_after["config_hash"],
                    "cited_standards": [s["standard_id"] for s in vessel_after["checklist"]["steps"]],
                },
                "health": engine.health_state(),
                "export_summary": export_summary.to_dict(),
            }
        finally:
            engine.close()


def run_degraded_scenario() -> dict[str, Any]:
    """Execute dirty/degraded edge cases verifying all 8 TRAP safeguards."""
    dirty = load_json_resource("sample_data/dirty_boiler_rag_cases.json")["dirty_cases"]
    by_id = {c["case_id"]: c for c in dirty}

    with tempfile.TemporaryDirectory() as tmpdir:
        engine = BoilerInspectEngine(db_path=Path(tmpdir) / "degraded_boiler.db")
        try:
            # 1. Fullwidth + Emoji UTF-8 byte & char alignment
            c1 = by_id["CASE-FULLWIDTH-OFFSET-01"]
            res_fw = engine.ask(
                inspector_id=c1["inspector_id"],
                certified_trades=c1["certified_trades"],
                query=c1["query"],
                history=c1["history"],
                session_id=c1["case_id"],
                as_of_date=c1["as_of_date"],
            )

            # 2. Cross-trade ACL gate
            c2 = by_id["CASE-CROSS-TRADE-ACL-02"]
            res_acl = engine.ask(
                inspector_id=c2["inspector_id"],
                certified_trades=c2["certified_trades"],
                query=c2["query"],
                history=c2["history"],
                session_id=c2["case_id"],
                as_of_date=c2["as_of_date"],
            )

            # 3. OOD free-energy rejection
            c3 = by_id["CASE-OOD-NOISE-03"]
            res_ood = engine.ask(
                inspector_id=c3["inspector_id"],
                certified_trades=c3["certified_trades"],
                query=c3["query"],
                history=c3["history"],
                session_id=c3["case_id"],
                as_of_date=c3["as_of_date"],
            )

            # 4. Expired credential -> empty authorized corpus
            c4 = by_id["CASE-EXPIRED-CREDENTIAL-04"]
            res_exp = engine.ask(
                inspector_id=c4["inspector_id"],
                certified_trades=c4["certified_trades"],
                query=c4["query"],
                history=c4["history"],
                session_id=c4["case_id"],
                as_of_date=c4["as_of_date"],
                credential_status=c4["credential_status"],
                valid_until=c4["valid_until"],
            )

            # 5. Cycle graph detection
            c5 = by_id["CASE-CYCLE-GRAPH-05"]
            cyc_report = engine.supersede_dag.validate_graph(
                extra_edges=[tuple(e) for e in c5["edges"]],
                raise_on_error=False,
            )

            # 6. Interval overlap conflict
            c6 = by_id["CASE-INTERVAL-OVERLAP-06"]
            overlap_dag = StandardSupersedeDagService(
                [
                    StandardEpochRecord(
                        standard_id=s["standard_id"],
                        family=s["family"],
                        version="v",
                        title=s["standard_id"],
                        status=s["status"],
                        effective_from=s["effective_from"],
                        effective_until=s["effective_until"],
                    )
                    for s in c6["standards"]
                ]
            )
            overlap_report = overlap_dag.validate_graph(raise_on_error=False)

            # 7. Extreme logits softmax parity
            c7 = by_id["CASE-EXTREME-LOGITS-07"]
            probs = stable_softmax(c7["logits"])
            ref_probs = decimal_reference_softmax(c7["logits"])
            max_diff = max(abs(a - b) for a, b in zip(probs, ref_probs))

            # 8. Stale revision optimistic lock rejection
            stale_error_code = ""
            try:
                engine.supersede_doc(
                    old_standard_id="TSG-21-2016",
                    new_standard_id="TSG-21-2024",
                    expected_revision=999,
                )
            except BoilerInspectError as exc:
                stale_error_code = exc.code

            return {
                "mode": "degraded",
                "status": "OK",
                "cases": {
                    "case_45_fullwidth_alignment": {
                        "alignment_verified": res_fw["turn_resolution"]["alignment_verified"],
                        "anaphora_resolved": res_fw["turn_resolution"]["equipment_state"]["anaphora_resolved"],
                        "checklist_status": res_fw["checklist"]["status"],
                    },
                    "ACL_cross_trade_block": {
                        "cross_trade_intent_blocked": res_acl["acl_decision"]["cross_trade_intent_blocked"],
                        "checklist_status": res_acl["checklist"]["status"],
                        "reason_code": res_acl["checklist"]["reason_code"],
                    },
                    "case_44_ood_rejection": {
                        "is_ood_rejected": res_ood["search_response"]["is_ood_rejected"],
                        "checklist_status": res_ood["checklist"]["status"],
                        "free_energy": res_ood["search_response"]["free_energy"],
                    },
                    "case_43_empty_authorized_set": {
                        "search_status": res_exp["search_response"]["status"],
                        "checklist_status": res_exp["checklist"]["status"],
                        "reason_code": res_exp["checklist"]["reason_code"],
                    },
                    "case_20_supersede_cycle": {
                        "valid": cyc_report.valid,
                        "cycles": [list(c) for c in cyc_report.cycles],
                    },
                    "case_25_interval_overlap": {
                        "valid": overlap_report.valid,
                        "overlaps": [o.to_dict() for o in overlap_report.overlaps],
                    },
                    "case_31_extreme_logits_softmax": {
                        "probs": probs,
                        "max_abs_err_vs_decimal": max_diff,
                    },
                    "case_26_stale_revision_reject": {
                        "error_code": stale_error_code,
                    },
                },
            }
        finally:
            engine.close()


_COMMAND_ALIASES: dict[str, str] = {
    "ammonia-demo": "ammonia-release-demo",
    "nh3-release-demo": "ammonia-release-demo",
    "liquid-ammonia-demo": "ammonia-release-demo",
    "release-publish": "publish-release",
    "publish-batch": "publish-release",
    "release-batch": "publish-release",
    "search-release": "release-search",
    "clause-release-search": "release-search",
}


def main(argv: Sequence[str] | None = None) -> int:
    normalized_argv = list(sys.argv[1:] if argv is None else argv)
    if normalized_argv and normalized_argv[0] in _COMMAND_ALIASES:
        normalized_argv[0] = _COMMAND_ALIASES[normalized_argv[0]]
    parser = argparse.ArgumentParser(prog="boiler_inspect_rag.cli", description="Boiler inspection RAG CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_demo = sub.add_parser("demo", help="Run end-to-end boiler/vessel inspection and supersession demo")
    p_demo.add_argument("--db-path", default=None)

    sub.add_parser("degraded", help="Run dirty/degraded TRAP validation scenarios")

    p_ask = sub.add_parser("ask-tsg", help="Query inspection regulation checklist")
    p_ask.add_argument("--inspector", required=True)
    p_ask.add_argument("--trades", required=True, help="Comma-separated trade codes")
    p_ask.add_argument("--query", required=True)
    p_ask.add_argument("--history", action="append", default=[])
    p_ask.add_argument("--as-of", default="2026-12-01")
    p_ask.add_argument("--db-path", default=None)

    p_sup = sub.add_parser("supersede-doc", help="Supersede a standard version via WAL optimistic lock")
    p_sup.add_argument("--old-id", required=True)
    p_sup.add_argument("--new-id", required=True)
    p_sup.add_argument("--expected-revision", type=int, required=True)
    p_sup.add_argument("--effective-from", default="2026-01-01")
    p_sup.add_argument("--reason", default="REGULATION_SUPERSEDED")
    p_sup.add_argument("--db-path", default=None)

    p_nh3 = sub.add_parser(
        "ammonia-release-demo",
        aliases=["ammonia-demo", "nh3-release-demo", "liquid-ammonia-demo"],
        help="Liquid ammonia tank partial-revision batch release full drill (reject/publish/switch)",
    )
    p_nh3.add_argument("--db-path", default=None)

    p_pub = sub.add_parser(
        "publish-release",
        aliases=["release-publish", "publish-batch", "release-batch"],
        help="Publish an M8 clause release batch from a JSON payload",
    )
    p_pub.add_argument("--payload", required=True, help="JSON file containing a ReleaseBatchRequest or a fixture with 'batches'")
    p_pub.add_argument("--batch-key", default=None, help="Select a named batch from a fixture file's 'batches' map")
    p_pub.add_argument("--strict", action="store_true", help="Raise/exit non-zero when the gate rejects")
    p_pub.add_argument("--journal", default=None, help="Optional JSONL journal path")

    p_rs = sub.add_parser(
        "release-search",
        aliases=["search-release", "clause-release-search"],
        help="Search the M8 release corpus (keyword/semantic/hybrid)",
    )
    p_rs.add_argument("--query", required=True)
    p_rs.add_argument("--mode", default="hybrid", choices=["keyword", "semantic", "hybrid", "bm25", "dense"])
    p_rs.add_argument("--family", default=None)
    p_rs.add_argument("--top-k", type=int, default=5)

    args = parser.parse_args(normalized_argv)
    if args.command == "demo":
        out = run_demo_scenario(Path(args.db_path) if args.db_path else None)
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    if args.command == "degraded":
        out = run_degraded_scenario()
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    if args.command == "ask-tsg":
        engine = BoilerInspectEngine(db_path=args.db_path)
        try:
            trades = [t.strip() for t in args.trades.split(",") if t.strip()]
            out = engine.ask(
                inspector_id=args.inspector,
                certified_trades=trades,
                query=args.query,
                history=args.history,
                as_of_date=args.as_of,
            )
            print(json.dumps(out, ensure_ascii=False, indent=2))
            return 0
        finally:
            engine.close()
    if args.command == "supersede-doc":
        engine = BoilerInspectEngine(db_path=args.db_path)
        try:
            res = engine.supersede_doc(
                old_standard_id=args.old_id,
                new_standard_id=args.new_id,
                expected_revision=args.expected_revision,
                effective_from=args.effective_from,
                reason=args.reason,
            )
            print(json.dumps(res.to_dict(), ensure_ascii=False, indent=2))
            return 0
        except BoilerInspectError as exc:
            print(json.dumps(exc.to_dict(), ensure_ascii=False, indent=2))
            return 2
        finally:
            engine.close()
    if args.command == "ammonia-release-demo":
        out = run_liquid_ammonia_release_scenario(Path(args.db_path) if args.db_path else None)
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0 if out.get("all_invariants_passed") else 3
    if args.command == "publish-release":
        payload = json.loads(Path(args.payload).read_text(encoding="utf-8"))
        request_data: Any = payload
        if args.batch_key:
            batches = payload.get("batches", {}) if isinstance(payload, dict) else {}
            if args.batch_key not in batches:
                print(json.dumps(
                    {"error_code": "ERR_UNKNOWN_RELEASE_BATCH",
                     "message": f"Batch key '{args.batch_key}' not found in {args.payload}",
                     "details": {"known_batch_keys": sorted(batches)}},
                    ensure_ascii=False, indent=2))
                return 2
            request_data = batches[args.batch_key]
        elif isinstance(payload, dict) and "request" in payload:
            request_data = payload["request"]
        service = RegulationReleaseService(
            clauses=payload.get("base_clauses") if isinstance(payload, dict) else None,
            groups=payload.get("groups") if isinstance(payload, dict) else None,
            journal_path=args.journal,
        )
        # Default service already seeds the ammonia fixture base when clauses omitted;
        # if the payload embeds its own base clauses they were passed above.
        try:
            result = service.publish_batch(request_data, strict=args.strict)
        except ReleasePublishError as exc:
            print(json.dumps(exc.to_dict(), ensure_ascii=False, indent=2))
            return 2
        print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
        return 0 if result.accepted else 2
    if args.command == "release-search":
        service = RegulationReleaseService()
        resp = service.search(
            args.query,
            mode=args.mode,
            family=args.family,
            top_k=args.top_k,
        )
        print(json.dumps(resp.to_dict(), ensure_ascii=False, indent=2))
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
