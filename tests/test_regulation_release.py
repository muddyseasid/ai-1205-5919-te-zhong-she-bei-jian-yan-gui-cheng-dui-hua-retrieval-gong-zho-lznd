"""Tests for M8 regulation clause batch release gate, atomic dual-index switch, and ammonia scenario."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from boiler_inspect_rag.cli import BoilerInspectEngine, main as cli_main
from boiler_inspect_rag.core import ReleasePublishError
from boiler_inspect_rag.regulation_release import (
    ERR_RELEASE_GROUP_INCOMPLETE,
    ERR_RELEASE_NO_CITABLE_CLAUSES,
    ERR_STALE_RELEASE_GENERATION,
    InspectionClauseGroup,
    RegulationReleaseService,
    ReleaseClause,
    load_liquid_ammonia_fixture,
    run_liquid_ammonia_release_scenario,
)
from boiler_inspect_rag.regulation_release.integration import build_engine_release_service
from boiler_inspect_rag.server import create_http_server

FIXTURE = load_liquid_ammonia_fixture()
BATCHES = FIXTURE["batches"]
PRESSURE_QUERY = "液氨储罐 PV-308 耐压试验压力系数和保压时间，气密性要求要一起看"
OLD_PHRASE = "压力系数统一取1.25"
NEW_PHRASE = "1.30倍"


def fixture_batch(key: str) -> dict:
    return json.loads(json.dumps(BATCHES[key]))


class TestAmmoniaFixtureAndBaseline(unittest.TestCase):
    def test_fixture_shape(self) -> None:
        self.assertEqual(len(FIXTURE["base_clauses"]), 9)
        self.assertEqual({g["group_id"] for g in FIXTURE["groups"]},
                         {"NH3-CHK-PT", "NH3-CHK-SAFETY", "NH3-CHK-CORROSION"})
        self.assertIn("B1_PRESSURE_TIGHTNESS", BATCHES)
        self.assertIn("B2_SAFETY_EMERGENCY", BATCHES)

    def test_default_service_serves_old_version_keyword_and_semantic(self) -> None:
        svc = RegulationReleaseService()
        self.assertEqual(svc.active_generation, 0)
        self.assertEqual(svc.active_release_id, "BASELINE")
        kw = svc.search_keyword(PRESSURE_QUERY, family="TSG-NH3", top_k=5)
        sem = svc.search_semantic(PRESSURE_QUERY, family="TSG-NH3", top_k=5)
        self.assertTrue(kw.hits)
        self.assertTrue(sem.hits)
        self.assertEqual(kw.hits[0].clause.clause_id, "NH3-8.3.1")
        self.assertIn(OLD_PHRASE, kw.hits[0].clause.text)
        self.assertEqual(kw.generation, 0)
        self.assertTrue(kw.consistent_generation and sem.consistent_generation)
        # Both surfaces report the same baseline generation even before any publish.
        self.assertEqual(svc.keyword_generation, svc.semantic_generation, 0)


class TestReleaseRejectionKeepsOldVersion(unittest.TestCase):
    def test_empty_batch_rejected_and_old_version_still_queryable(self) -> None:
        svc = RegulationReleaseService()
        before = svc.search_keyword(PRESSURE_QUERY, family="TSG-NH3", top_k=3)
        before_text = before.hits[0].clause.text

        result = svc.publish_batch(fixture_batch("INVALID_EMPTY"))
        self.assertFalse(result.accepted)
        self.assertEqual(result.status, "REJECTED")
        self.assertIn(ERR_RELEASE_NO_CITABLE_CLAUSES, result.rejection_codes)
        # No generation advance, no snapshot swap.
        self.assertEqual(svc.active_generation, 0)
        after = svc.search_keyword(PRESSURE_QUERY, family="TSG-NH3", top_k=3)
        self.assertEqual(after.hits[0].clause.clause_id, "NH3-8.3.1")
        self.assertEqual(after.hits[0].clause.text, before_text)
        self.assertIn(OLD_PHRASE, after.hits[0].clause.text)
        self.assertEqual(len(svc.rejection_log), 1)

    def test_whitespace_only_batch_rejected(self) -> None:
        svc = RegulationReleaseService()
        result = svc.publish_batch(fixture_batch("INVALID_WHITESPACE_ONLY"))
        self.assertFalse(result.accepted)
        self.assertIn(ERR_RELEASE_NO_CITABLE_CLAUSES, result.rejection_codes)
        self.assertEqual(svc.active_generation, 0)

    def test_incomplete_co_required_group_rejected_lists_missing_clause(self) -> None:
        svc = RegulationReleaseService()
        result = svc.publish_batch(fixture_batch("INVALID_GROUP_INCOMPLETE"))
        self.assertFalse(result.accepted)
        self.assertIn(ERR_RELEASE_GROUP_INCOMPLETE, result.rejection_codes)
        rejection = result.report.first_rejection
        assert rejection is not None
        self.assertIn("NH3-9.2.3", rejection.details["missing_clause_ids"])
        # The group check structure records present vs missing.
        safety_check = next(c for c in result.report.group_checks if c.group_id == "NH3-CHK-SAFETY")
        self.assertFalse(safety_check.complete)
        self.assertIn("NH3-9.2.3", safety_check.missing_clause_ids)
        # Atomic no-op: old corpus and generation unchanged.
        self.assertEqual(svc.active_generation, 0)
        self.assertIsNone(svc.get_clause("NH3-9.2.3"))

    def test_stale_expected_generation_rejected(self) -> None:
        svc = RegulationReleaseService()
        req = fixture_batch("B1_PRESSURE_TIGHTNESS")
        req["expected_generation"] = 99
        result = svc.publish_batch(req)
        self.assertFalse(result.accepted)
        self.assertIn(ERR_STALE_RELEASE_GENERATION, result.rejection_codes)
        self.assertEqual(svc.active_generation, 0)

    def test_strict_mode_raises_domain_error(self) -> None:
        svc = RegulationReleaseService()
        with self.assertRaises(ReleasePublishError) as ctx:
            svc.publish_batch(fixture_batch("INVALID_EMPTY"), strict=True)
        self.assertEqual(ctx.exception.code, ERR_RELEASE_NO_CITABLE_CLAUSES)
        self.assertEqual(svc.active_generation, 0)


class TestB1PublishAtomicDualSwitch(unittest.TestCase):
    def setUp(self) -> None:
        self.svc = RegulationReleaseService()
        self.result = self.svc.publish_batch(fixture_batch("B1_PRESSURE_TIGHTNESS"))

    def test_b1_published_with_complete_group_and_switch_info(self) -> None:
        self.assertTrue(self.result.accepted)
        self.assertEqual(self.result.status, "PUBLISHED")
        self.assertEqual(self.result.generation, 1)
        self.assertTrue(self.result.report.valid)
        pt_check = next(c for c in self.result.report.group_checks if c.group_id == "NH3-CHK-PT")
        self.assertTrue(pt_check.complete)
        self.assertEqual(set(pt_check.present_clause_ids), {"NH3-8.3.1", "NH3-8.3.2", "NH3-9.1.2"})
        switch = self.result.switch
        assert switch is not None
        self.assertEqual(switch.keyword_index_generation, switch.semantic_index_generation, 1)
        self.assertTrue(switch.generations_equal)
        self.assertFalse(switch.restart_required)
        self.assertEqual(self.svc.active_generation, 1)
        self.assertEqual(self.svc.keyword_generation, self.svc.semantic_generation, 1)

    def test_keyword_and_semantic_surfaces_switch_together_to_new_text(self) -> None:
        kw = self.svc.search_keyword(PRESSURE_QUERY, family="TSG-NH3", top_k=5)
        sem = self.svc.search_semantic(PRESSURE_QUERY, family="TSG-NH3", top_k=5)
        hybrid = self.svc.search_hybrid(PRESSURE_QUERY, family="TSG-NH3", top_k=5)
        for resp in (kw, sem, hybrid):
            self.assertEqual(resp.generation, 1)
            self.assertTrue(resp.consistent_generation)
            self.assertTrue(all(h.config_hash == self.result.config_hash for h in resp.hits))
        self.assertEqual(kw.hits[0].clause.clause_id, "NH3-8.3.1")
        new_831 = self.svc.get_clause("NH3-8.3.1")
        assert new_831 is not None
        self.assertIn(NEW_PHRASE, new_831.text)
        self.assertIn("氦质谱检漏仪", self.svc.get_clause("NH3-8.3.2").text)  # type: ignore[union-attr]
        # Active family corpus is entirely the new standard id: no old/new mixing.
        nh3_active = [c for c in self.svc.active_clauses() if c.family == "TSG-NH3"]
        self.assertTrue(nh3_active)
        self.assertTrue(all(c.standard_id == "TSG-NH3-2026" for c in nh3_active))
        active_blob = "\n".join(c.text for c in nh3_active)
        self.assertNotIn(OLD_PHRASE, active_blob)

    def test_carried_clauses_are_preserved_not_deleted(self) -> None:
        base_ids = {c["clause_id"] for c in FIXTURE["base_clauses"]}
        active_ids = {c.clause_id for c in self.svc.active_clauses()}
        self.assertTrue(base_ids.issubset(active_ids))
        carried = self.svc.get_clause("NH3-9.1.2")
        base_912 = next(c for c in FIXTURE["base_clauses"] if c["clause_id"] == "NH3-9.1.2")
        assert carried is not None
        self.assertTrue(carried.carried)
        self.assertEqual(carried.text, base_912["text"])
        self.assertEqual(carried.standard_id, "TSG-NH3-2026")

    def test_previous_version_and_old_text_remain_queryable(self) -> None:
        old_831 = self.svc.get_clause("NH3-8.3.1", release_id="BASELINE")
        assert old_831 is not None
        self.assertIn(OLD_PHRASE, old_831.text)
        archived = self.svc.search_keyword(PRESSURE_QUERY, family="TSG-NH3", release_id="BASELINE", top_k=3)
        self.assertEqual(archived.generation, 0)
        self.assertEqual(archived.hits[0].clause.clause_id, "NH3-8.3.1")
        self.assertIn(OLD_PHRASE, archived.hits[0].clause.text)
        versions = [v.release_id for v in self.svc.list_versions(family="TSG-NH3")]
        self.assertIn("BASELINE", versions)
        self.assertIn("REL-NH3-2026-B1", versions)


class TestB2IncrementalMerge(unittest.TestCase):
    def test_b2_completes_safety_group_and_keeps_b1_amendment(self) -> None:
        svc = RegulationReleaseService()
        b1 = svc.publish_batch(fixture_batch("B1_PRESSURE_TIGHTNESS"))
        self.assertTrue(b1.accepted)
        b2 = svc.publish_batch(fixture_batch("B2_SAFETY_EMERGENCY"))
        self.assertTrue(b2.accepted)
        self.assertEqual(b2.generation, 2)
        safety = next(c for c in b2.report.group_checks if c.group_id == "NH3-CHK-SAFETY")
        self.assertTrue(safety.complete)
        self.assertEqual(set(safety.present_clause_ids),
                         {"NH3-9.2.1", "NH3-9.2.2", "NH3-4.4.1", "NH3-9.2.3"})
        new_923 = svc.get_clause("NH3-9.2.3")
        self.assertIsNotNone(new_923)
        self.assertTrue(new_923.citable)
        self.assertIn("故障安全", new_923.text)  # type: ignore[union-attr]
        # B1's amended wording survives the later merge.
        self.assertIn(NEW_PHRASE, svc.get_clause("NH3-8.3.1").text)  # type: ignore[union-attr]
        # Carried safety clause untouched.
        self.assertIn("关闭时间不得大于10s", svc.get_clause("NH3-9.2.2").text)  # type: ignore[union-attr]
        kw = svc.search_keyword("液氨储罐 紧急切断阀 关闭时间 联锁动作试验", family="TSG-NH3", top_k=5)
        sem = svc.search_semantic("安全阀整定压力和紧急切断阀故障安全联锁", family="TSG-NH3", top_k=5)
        self.assertEqual(kw.generation, sem.generation, 2)
        self.assertTrue(kw.consistent_generation and sem.consistent_generation)
        ids = {h.clause.clause_id for h in kw.hits} | {h.clause.clause_id for h in sem.hits}
        self.assertTrue({"NH3-9.2.1", "NH3-9.2.2", "NH3-9.2.3", "NH3-4.4.1"} & ids)
        self.assertEqual(len(svc.list_versions(family="TSG-NH3")), 3)


class TestCustomMergeAndGateRules(unittest.TestCase):
    def _service(self, groups=()):
        clauses = [
            ReleaseClause("C1", "旧版耐压试验系数为1.25的原文。", standard_id="FAM-OLD", family="FAM",
                          allowed_trades=("VESSEL_COMPREHENSIVE",), inspection_action="耐压"),
            ReleaseClause("C2", "沿用的气密性试验条文原文保持不变。", standard_id="FAM-OLD", family="FAM",
                          allowed_trades=("VESSEL_COMPREHENSIVE",), inspection_action="气密"),
        ]
        return RegulationReleaseService(clauses=clauses, groups=groups)

    def test_complete_group_partial_batch_publishes_and_reattributes_carried(self) -> None:
        groups = [InspectionClauseGroup("G-PT", "耐压检查", "FAM", ("C1", "C2"))]
        svc = self._service(groups)
        req = {
            "release_id": "R1", "family": "FAM", "new_standard_id": "FAM-NEW",
            "base_standard_id": "FAM-OLD", "effective_from": "2026-12-01",
            "group_ids": ["G-PT"],
            "changes": [
                {"clause_id": "C1", "action": "AMENDED", "text": "新版耐压系数提高到1.30的原文。",
                 "allowed_trades": ["VESSEL_COMPREHENSIVE"]},
                {"clause_id": "C2", "action": "CARRIED_OVER",
                 "text": "沿用的气密性试验条文原文保持不变。", "allowed_trades": ["VESSEL_COMPREHENSIVE"]},
            ],
        }
        res = svc.publish_batch(req)
        self.assertTrue(res.accepted, msg=res.report.to_dict())
        self.assertEqual(svc.get_clause("C1").standard_id, "FAM-NEW")
        self.assertIn("1.30", svc.get_clause("C1").text)
        c2 = svc.get_clause("C2")
        self.assertEqual(c2.standard_id, "FAM-NEW")
        self.assertTrue(c2.carried)
        self.assertEqual(c2.text, "沿用的气密性试验条文原文保持不变。")

    def test_missing_co_required_clause_blocks_partial_publish(self) -> None:
        groups = [InspectionClauseGroup("G-SAFE", "安全检查", "FAM", ("C1", "C2", "C3"))]
        svc = self._service(groups)
        req = {
            "release_id": "R2", "family": "FAM", "new_standard_id": "FAM-NEW",
            "base_standard_id": "FAM-OLD", "effective_from": "2026-12-01",
            "group_ids": ["G-SAFE"],
            "changes": [{"clause_id": "C1", "action": "AMENDED", "text": "只修订C1的新原文。"}],
        }
        res = svc.publish_batch(req)
        self.assertFalse(res.accepted)
        self.assertIn(ERR_RELEASE_GROUP_INCOMPLETE, res.rejection_codes)
        self.assertEqual(res.report.first_rejection.details["missing_clause_ids"], ["C3"])
        self.assertEqual(svc.active_generation, 0)

    def test_revoke_removes_active_text_but_archives_it(self) -> None:
        svc = self._service()
        req = {
            "release_id": "R3", "family": "FAM", "new_standard_id": "FAM-NEW",
            "base_standard_id": "FAM-OLD", "effective_from": "2026-12-01",
            "changes": [
                {"clause_id": "C1", "action": "AMENDED", "text": "C1修订后新原文。"},
                {"clause_id": "C2", "action": "REVOKED", "text": "C2被废止的旧原文。"},
            ],
        }
        res = svc.publish_batch(req)
        self.assertTrue(res.accepted, msg=res.report.to_dict())
        self.assertIsNone(svc.get_clause("C2"))
        archived = svc.get_revoked_clause("C2", release_id="R3")
        self.assertIsNotNone(archived)
        self.assertIn("废止", archived.text)
        self.assertEqual({c.clause_id for c in svc.active_clauses()}, {"C1"})

    def test_amend_with_new_id_requires_paired_revocation(self) -> None:
        svc = self._service()
        req = {
            "release_id": "R4", "family": "FAM", "new_standard_id": "FAM-NEW",
            "base_standard_id": "FAM-OLD", "effective_from": "2026-12-01",
            "changes": [
                {"clause_id": "C1-NEW", "action": "AMENDED", "replaces_clause_id": "C1",
                 "text": "替代C1的新条文原文。"},
            ],
        }
        res = svc.publish_batch(req)
        self.assertFalse(res.accepted)
        self.assertIn("ERR_RELEASE_OLD_TEXT_NOT_REVOKED", res.rejection_codes)
        # Pair the old clause with an explicit REVOKED in the same batch -> accepted.
        req["changes"].append({"clause_id": "C1", "action": "REVOKED"})
        res2 = svc.publish_batch(req)
        self.assertTrue(res2.accepted, msg=res2.report.to_dict())
        self.assertIsNotNone(svc.get_clause("C1-NEW"))
        self.assertIsNone(svc.get_clause("C1"))

    def test_carried_text_mismatch_rejected(self) -> None:
        svc = self._service()
        req = {
            "release_id": "R5", "family": "FAM", "new_standard_id": "FAM-NEW",
            "base_standard_id": "FAM-OLD", "effective_from": "2026-12-01",
            "changes": [
                {"clause_id": "C2", "action": "CARRIED_OVER", "text": "偷偷改过的沿用条文文本。"},
            ],
        }
        res = svc.publish_batch(req)
        self.assertFalse(res.accepted)
        self.assertIn("ERR_RELEASE_CARRIED_TEXT_MISMATCH", res.rejection_codes)

    def test_duplicate_and_unknown_action_and_bad_date(self) -> None:
        svc = self._service()
        dup = {
            "release_id": "R6", "family": "FAM", "new_standard_id": "FAM-NEW",
            "base_standard_id": "FAM-OLD", "effective_from": "2026-12-01",
            "changes": [
                {"clause_id": "C1", "action": "ADDED", "text": "a"},
                {"clause_id": "C1", "action": "ADDED", "text": "b"},
            ],
        }
        self.assertIn("ERR_RELEASE_DUPLICATE_CHANGE", svc.publish_batch(dup).rejection_codes)

        unknown = {
            "release_id": "R7", "family": "FAM", "new_standard_id": "FAM-NEW",
            "base_standard_id": "FAM-OLD", "effective_from": "2026-12-01",
            "changes": [{"clause_id": "C1", "action": "MAGIC", "text": "x"}],
        }
        self.assertIn("ERR_RELEASE_UNKNOWN_CHANGE_ACTION", svc.publish_batch(unknown).rejection_codes)

        bad_date = {
            "release_id": "R8", "family": "FAM", "new_standard_id": "FAM-NEW",
            "base_standard_id": "FAM-OLD", "effective_from": "2026/12/01",
            "changes": [{"clause_id": "C1", "action": "AMENDED", "text": "x"}],
        }
        self.assertIn("ERR_RELEASE_INVALID_EFFECTIVE_DATE", svc.publish_batch(bad_date).rejection_codes)

    def test_unknown_group_reference_rejected(self) -> None:
        svc = self._service()
        req = {
            "release_id": "R9", "family": "FAM", "new_standard_id": "FAM-NEW",
            "base_standard_id": "FAM-OLD", "effective_from": "2026-12-01",
            "group_ids": ["G-NOPE"],
            "changes": [{"clause_id": "C1", "action": "AMENDED", "text": "新原文。"}],
        }
        res = svc.publish_batch(req)
        self.assertFalse(res.accepted)
        self.assertIn("ERR_RELEASE_UNKNOWN_CHECK_GROUP", res.rejection_codes)


class TestJournalAndLedger(unittest.TestCase):
    def test_journal_records_attempts_and_ledger_exports(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            journal = Path(td) / "release.jsonl"
            svc = RegulationReleaseService(journal_path=journal)
            svc.publish_batch(fixture_batch("INVALID_EMPTY"))
            svc.publish_batch(fixture_batch("B1_PRESSURE_TIGHTNESS"))
            events = svc.journal.read_events()
            self.assertTrue(any(e["event"] == "RELEASE_REJECTED" for e in events))
            self.assertTrue(any(e["event"] == "RELEASE_PUBLISHED" for e in events))
            ledger_path = Path(td) / "ledger.json"
            svc.export_ledger(ledger_path)
            ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
            self.assertEqual(ledger["active_generation"], 1)
            self.assertGreaterEqual(len(ledger["versions"]), 2)
            self.assertEqual(len(ledger["groups"]), 3)


class TestEngineWiring(unittest.TestCase):
    def test_engine_release_service_switches_m4_and_m3(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            engine = BoilerInspectEngine(db_path=Path(td) / "wired.db")
            try:
                svc = build_engine_release_service(engine)
                rejected = engine.publish_release_batch(fixture_batch("INVALID_GROUP_INCOMPLETE"))
                self.assertFalse(rejected.accepted)
                self.assertEqual(engine.clause_search.get_clause("NH3-8.3.1").standard_id, "TSG-NH3-2019")

                published = engine.publish_release_batch(fixture_batch("B1_PRESSURE_TIGHTNESS"))
                self.assertTrue(published.accepted)
                clause = engine.clause_search.get_clause("NH3-8.3.1")
                self.assertIsNotNone(clause)
                self.assertEqual(clause.standard_id, "TSG-NH3-2026")
                self.assertIn(NEW_PHRASE, clause.text)
                resolution = engine.supersede_dag.resolve_standard("TSG-NH3-2026", as_of_date="2026-12-06")
                self.assertTrue(resolution.is_active)
                old_resolution = engine.supersede_dag.resolve_standard("TSG-NH3-2019", as_of_date="2026-12-06")
                self.assertFalse(old_resolution.is_active)
                # M7 audit received the generation broadcast.
                events = engine.dossier_service.list_epoch_events(limit=10)
                self.assertTrue(any(e.action == "RELEASE_BATCH_PUBLISHED" for e in events))
                health = engine.health_state()
                self.assertEqual(health["release_generation"], 1)
            finally:
                engine.close()


class TestAmmoniaScenarioRunner(unittest.TestCase):
    def test_full_scenario_all_invariants_pass_with_temp_db(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out = run_liquid_ammonia_release_scenario(db_path=Path(td) / "scenario.db")
            self.assertEqual(out["status"], "OK", msg=json.dumps(out["invariants"], ensure_ascii=False, indent=2))
            self.assertTrue(out["all_invariants_passed"])
            failed = [k for k, ok in out["invariants"].items() if not ok]
            self.assertEqual(failed, [])
            self.assertTrue(out["engine_after_b1"]["checklist_status"] == "VERIFIED")
            self.assertIn("TSG-NH3-2026", out["engine_after_b1"]["cited_standards"])
            self.assertIn("TSG-NH3-2026", out["engine_after_b2"]["cited_standards"])

    def test_alias_entrypoint_exists(self) -> None:
        from boiler_inspect_rag.regulation_release import run_ammonia_tank_release_demo

        with tempfile.TemporaryDirectory() as td:
            out = run_ammonia_tank_release_demo(db_path=Path(td) / "alias.db")
            self.assertTrue(out["all_invariants_passed"])


class TestReleaseHttpApi(unittest.TestCase):
    def _post(self, base: str, path: str, payload: dict):
        req = urllib.request.Request(
            f"{base}{path}",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def test_http_validate_publish_search_and_strict_422(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            httpd = create_http_server(host="127.0.0.1", port=0, db_path=Path(td) / "http_release.db")
            port = httpd.server_address[1]
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{port}"
            try:
                with urllib.request.urlopen(f"{base}/api/v1/boiler-rag/release/groups", timeout=5) as resp:
                    groups = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(groups["count"], 3)

                status, report = self._post(base, "/api/v1/boiler-rag/release/validate",
                                            {"batch_key": "INVALID_EMPTY"})
                self.assertEqual(status, 200)
                self.assertFalse(report["valid"])
                self.assertIn(ERR_RELEASE_NO_CITABLE_CLAUSES, report["rejection_codes"])

                status, rejected = self._post(base, "/api/v1/boiler-rag/release/publish",
                                              {"batch_key": "INVALID_GROUP_INCOMPLETE"})
                self.assertEqual(status, 200)
                self.assertFalse(rejected["accepted"])

                status, published = self._post(base, "/api/v1/boiler-rag/release/publish",
                                                {"batch_key": "B1_PRESSURE_TIGHTNESS"})
                self.assertEqual(status, 200)
                self.assertTrue(published["accepted"])
                self.assertEqual(published["generation"], 1)

                with urllib.request.urlopen(
                    f"{base}/api/v1/boiler-rag/release/search?query="
                    + urllib.parse.quote(PRESSURE_QUERY) + "&mode=keyword&family=TSG-NH3",
                    timeout=5,
                ) as resp:
                    search = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(search["generation"], 1)
                self.assertTrue(search["consistent_generation"])
                self.assertEqual(search["hits"][0]["clause_id"], "NH3-8.3.1")
                self.assertIn(NEW_PHRASE, search["hits"][0]["evidence_text"])

                with urllib.request.urlopen(f"{base}/api/v1/boiler-rag/release/versions", timeout=5) as resp:
                    versions = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(versions["active_generation"], 1)
                self.assertGreaterEqual(len(versions["versions"]), 2)

                # Strict rejection maps to 422.
                strict_req = urllib.request.Request(
                    f"{base}/api/v1/boiler-rag/release/publish",
                    data=json.dumps({"batch_key": "INVALID_EMPTY", "strict": True}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as err:
                    urllib.request.urlopen(strict_req, timeout=5)
                self.assertEqual(err.exception.code, 422)

                # Unknown fixture batch maps to 400.
                with self.assertRaises(urllib.error.HTTPError) as err2:
                    self._post(base, "/api/v1/boiler-rag/release/publish", {"batch_key": "NO_SUCH_BATCH"})
                self.assertEqual(err2.exception.code, 400)

                # Route table advertises the new endpoints.
                with urllib.request.urlopen(f"{base}/routes", timeout=5) as resp:
                    routes = json.loads(resp.read().decode("utf-8"))
                paths = {r["path"] for r in routes["routes"]}
                self.assertIn("/api/v1/boiler-rag/release/publish", paths)
                self.assertIn("/api/v1/boiler-rag/release/search", paths)
            finally:
                httpd.shutdown()
                httpd.engine.close()
                httpd.server_close()


class TestReleaseCli(unittest.TestCase):
    def test_release_search_cli(self) -> None:
        rc = cli_main(["release-search", "--query", "液氨储罐耐压试验压力系数",
                       "--mode", "keyword", "--family", "TSG-NH3", "--top-k", "3"])
        self.assertEqual(rc, 0)

    def test_publish_release_cli_from_payload(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            payload = Path(td) / "b1.json"
            payload.write_text(json.dumps(fixture_batch("B1_PRESSURE_TIGHTNESS"), ensure_ascii=False),
                               encoding="utf-8")
            rc = cli_main(["publish-release", "--payload", str(payload)])
            self.assertEqual(rc, 0)

    def test_publish_release_cli_rejected_returns_exit_2(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            payload = Path(td) / "empty.json"
            payload.write_text(json.dumps(fixture_batch("INVALID_EMPTY"), ensure_ascii=False),
                               encoding="utf-8")
            rc = cli_main(["publish-release", "--payload", str(payload)])
            self.assertEqual(rc, 2)

    def test_ammonia_demo_cli(self) -> None:
        rc = cli_main(["ammonia-release-demo"])
        self.assertEqual(rc, 0)


if __name__ == "__main__":
    unittest.main()
