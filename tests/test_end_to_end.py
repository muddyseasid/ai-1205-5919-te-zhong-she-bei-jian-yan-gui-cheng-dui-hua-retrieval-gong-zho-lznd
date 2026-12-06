"""End-to-end integration tests: full RAG pipeline, cross-module propagation, CLI, and live HTTP server."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from boiler_inspect_rag.cli import (
    BoilerInspectEngine,
    run_degraded_scenario,
    run_demo_scenario,
)
from boiler_inspect_rag.server import create_http_server


class TestEndToEndBoilerInspectRag(unittest.TestCase):
    def test_multiturn_boiler_ask_and_zero_revoked_citations(self) -> None:
        """Full M1..M7 flow resolves anaphora across turns and cites only active authorized standards."""
        with tempfile.TemporaryDirectory() as tmpdir:
            engine = BoilerInspectEngine(db_path=Path(tmpdir) / "e2e_boiler.db")
            try:
                res = engine.ask(
                    inspector_id="INSP-3108",
                    certified_trades=["BOILER_PERIODIC"],
                    history=["准备定检一台蒸汽锅炉 GL-2024-09，工作压力 2.5MPa。"],
                    query="查一下这台设备的水压试验压力与安全阀整定压力",
                    session_id="SES-E2E-1",
                )
                self.assertEqual(res["checklist"]["status"], "VERIFIED")
                self.assertTrue(res["turn_resolution"]["equipment_state"]["anaphora_resolved"])
                self.assertTrue(res["checklist"]["zero_revoked_citations"])
                self.assertTrue(res["checklist"]["zero_unauthorized_citations"])
                cited_stds = {s["standard_id"] for s in res["checklist"]["steps"]}
                self.assertNotIn("TSG-G0001-2012", cited_stds)
                self.assertIn("TSG-11-2020", cited_stds)
            finally:
                engine.close()

    def test_supersede_and_rollback_propagate_hash_across_modules(self) -> None:
        """Publishing TSG-21-2024 and rolling back updates config_hash in M3, M4, M7 and switches citations."""
        with tempfile.TemporaryDirectory() as tmpdir:
            engine = BoilerInspectEngine(db_path=Path(tmpdir) / "e2e_prop.db")
            try:
                before = engine.ask(
                    inspector_id="INSP-4205",
                    certified_trades=["VESSEL_COMPREHENSIVE"],
                    query="液氨储罐 PV-308 耐压试验压力系数和保压时间",
                )
                before_stds = [s["standard_id"] for s in before["checklist"]["steps"]]
                self.assertIn("TSG-21-2016", before_stds)

                mut = engine.supersede_doc(
                    old_standard_id="TSG-21-2016",
                    new_standard_id="TSG-21-2024",
                    expected_revision=1,
                    effective_from="2026-01-01",
                )
                self.assertEqual(len(mut.propagated_modules), 3)
                health = engine.health_state()
                self.assertEqual(health["module_hashes"]["standard_supersede_dag"], mut.new_config_hash)
                self.assertEqual(health["module_hashes"]["pressure_clause_search"], mut.new_config_hash)
                self.assertEqual(health["module_hashes"]["boiler_rag_dossier"], mut.new_config_hash)

                after = engine.ask(
                    inspector_id="INSP-4205",
                    certified_trades=["VESSEL_COMPREHENSIVE"],
                    query="液氨储罐 PV-308 耐压试验压力系数和保压时间",
                )
                after_stds = [s["standard_id"] for s in after["checklist"]["steps"]]
                self.assertNotIn("TSG-21-2016", after_stds)
                self.assertIn("TSG-21-2024", after_stds)

                rb = engine.rollback_doc(target_revision=1, expected_revision=2)
                self.assertEqual(rb.new_revision, 3)
                restored = engine.ask(
                    inspector_id="INSP-4205",
                    certified_trades=["VESSEL_COMPREHENSIVE"],
                    query="液氨储罐 PV-308 耐压试验压力系数和保压时间",
                )
                self.assertIn("TSG-21-2016", [s["standard_id"] for s in restored["checklist"]["steps"]])
            finally:
                engine.close()

    def test_cli_demo_returns_valid_structured_output(self) -> None:
        """CLI demo scenario executes end-to-end and outputs supersession + export summary."""
        out = run_demo_scenario()
        self.assertEqual(out["mode"], "demo")
        self.assertEqual(out["status"], "OK")
        self.assertEqual(out["supersede_mutation"]["new_revision"], 2)
        self.assertIn("TSG-21-2024", out["vessel_after_supersede"]["cited_standards"])
        self.assertGreaterEqual(out["export_summary"]["exported_dossiers"], 3)

    def test_cli_degraded_verifies_all_traps(self) -> None:
        """CLI degraded scenario exercises all 8 TRAP safeguards cleanly."""
        out = run_degraded_scenario()
        self.assertEqual(out["mode"], "degraded")
        cases = out["cases"]
        self.assertTrue(cases["case_45_fullwidth_alignment"]["alignment_verified"])
        self.assertTrue(cases["ACL_cross_trade_block"]["cross_trade_intent_blocked"])
        self.assertTrue(cases["case_44_ood_rejection"]["is_ood_rejected"])
        self.assertEqual(cases["case_43_empty_authorized_set"]["search_status"], "EMPTY_AUTHORIZED_CORPUS")
        self.assertFalse(cases["case_20_supersede_cycle"]["valid"])
        self.assertFalse(cases["case_25_interval_overlap"]["valid"])
        self.assertLess(cases["case_31_extreme_logits_softmax"]["max_abs_err_vs_decimal"], 1e-6)
        self.assertEqual(cases["case_26_stale_revision_reject"]["error_code"], "ERR_STALE_REVISION")

    def test_live_http_server_ask_supersede_rollback_and_recent_dossiers(self) -> None:
        """Live ThreadingHTTPServer handles /healthz, /routes, /ask, /doc/supersede, /doc/rollback, and /dossiers/recent."""
        with tempfile.TemporaryDirectory() as tmpdir:
            httpd = create_http_server(host="127.0.0.1", port=0, db_path=Path(tmpdir) / "http_e2e.db")
            port = httpd.server_address[1]
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{port}"
            try:
                with urllib.request.urlopen(f"{base}/healthz", timeout=3) as resp:
                    health = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(health["status"], "ok")
                self.assertEqual(health["epoch_revision"], 1)

                with urllib.request.urlopen(f"{base}/routes", timeout=3) as resp:
                    routes = json.loads(resp.read().decode("utf-8"))
                self.assertGreaterEqual(len(routes["routes"]), 6)

                ask_req = urllib.request.Request(
                    f"{base}/api/v1/boiler-rag/ask",
                    data=json.dumps({
                        "inspector_id": "INSP-3108",
                        "certified_trades": ["BOILER_PERIODIC"],
                        "history": ["蒸汽锅炉 GL-2024-09 工作压力 2.5MPa"],
                        "query": "这台设备的水压试验压力怎么定",
                    }).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(ask_req, timeout=3) as resp:
                    ask_body = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(ask_body["checklist"]["status"], "VERIFIED")

                sup_req = urllib.request.Request(
                    f"{base}/api/v1/boiler-rag/doc/supersede",
                    data=json.dumps({
                        "old_standard_id": "TSG-21-2016",
                        "new_standard_id": "TSG-21-2024",
                        "expected_revision": 1,
                        "effective_from": "2026-01-01",
                    }).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(sup_req, timeout=3) as resp:
                    sup_body = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(sup_body["new_revision"], 2)

                # Stale revision over HTTP returns 409 Conflict
                stale_req = urllib.request.Request(
                    f"{base}/api/v1/boiler-rag/doc/supersede",
                    data=json.dumps({
                        "old_standard_id": "TSG-11-2020",
                        "new_standard_id": "TSG-11-2027",
                        "expected_revision": 1,
                        "effective_from": "2027-01-01",
                    }).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as http_err:
                    urllib.request.urlopen(stale_req, timeout=3)
                self.assertEqual(http_err.exception.code, 409)

                rb_req = urllib.request.Request(
                    f"{base}/api/v1/boiler-rag/doc/rollback",
                    data=json.dumps({"target_revision": 1, "expected_revision": 2}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(rb_req, timeout=3) as resp:
                    rb_body = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(rb_body["new_revision"], 3)

                with urllib.request.urlopen(f"{base}/api/v1/boiler-rag/dossiers/recent?limit=5", timeout=3) as resp:
                    dossiers = json.loads(resp.read().decode("utf-8"))
                self.assertGreaterEqual(dossiers["count"], 1)
            finally:
                httpd.shutdown()
                httpd.engine.close()
                httpd.server_close()

    def test_circuit_breaker_halts_retrieval_and_recovery_resumes(self) -> None:
        """Tripping M6 circuit breaker halts ask pipeline until closed with valid optimistic revision."""
        with tempfile.TemporaryDirectory() as tmpdir:
            engine = BoilerInspectEngine(db_path=Path(tmpdir) / "e2e_cb.db")
            try:
                engine.epoch_db.set_circuit_breaker(expected_revision=1, circuit_open=True, reason="Emergency stop")
                halted = engine.ask(
                    inspector_id="INSP-3108",
                    certified_trades=["BOILER_PERIODIC"],
                    query="锅炉水压试验",
                )
                self.assertEqual(halted["status"], "CIRCUIT_OPEN")
                self.assertEqual(halted["reason_code"], "ERR_EPOCH_CIRCUIT_OPEN")

                engine.epoch_db.set_circuit_breaker(expected_revision=2, circuit_open=False, reason="Cleared")
                resumed = engine.ask(
                    inspector_id="INSP-3108",
                    certified_trades=["BOILER_PERIODIC"],
                    query="锅炉水压试验 2.5MPa",
                )
                self.assertEqual(resumed["checklist"]["status"], "VERIFIED")
            finally:
                engine.close()


if __name__ == "__main__":
    unittest.main()
