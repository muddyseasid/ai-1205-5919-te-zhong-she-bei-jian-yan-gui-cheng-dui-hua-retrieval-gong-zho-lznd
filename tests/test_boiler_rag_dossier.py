"""Independent unit tests for M7 boiler_rag_dossier."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from boiler_inspect_rag.boiler_rag_dossier import BoilerRagDossierService
from boiler_inspect_rag.evidence_span_verifier import EvidenceSpanVerifierService
from boiler_inspect_rag.pressure_clause_search import PressureClauseSearchService
from boiler_inspect_rag.standard_supersede_dag import StandardSupersedeDagService
from boiler_inspect_rag.trade_role_acl_gate import (
    InspectorCredential,
    TradeRoleAclGateService,
)
from boiler_inspect_rag.vessel_turn_resolver import VesselTurnResolverService


class TestBoilerRagDossier(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "dossier_test.db"
        self.dossier = BoilerRagDossierService(db_path=self.db_path, initial_config_hash="init-hash-1")
        self.resolver = VesselTurnResolverService()
        self.gate = TradeRoleAclGateService()
        self.dag = StandardSupersedeDagService(epoch_config_hash="init-hash-1")
        self.search = PressureClauseSearchService(supersede_service=self.dag)
        self.verifier = EvidenceSpanVerifierService()
        self.clause_map = {
            m.clause_id: c
            for m in self.search.export_security_metadata()
            if (c := self.search.get_clause(m.clause_id)) is not None
        }

    def tearDown(self) -> None:
        self.dossier.close()
        self._tmp.cleanup()

    def _create_sample_dossier(self, query: str, session_id: str = "SES-D1", trades: tuple[str, ...] = ("BOILER_PERIODIC",)):
        turn = self.resolver.resolve_turns(query)
        cred = InspectorCredential(inspector_id="INSP-3108", certified_trades=trades)
        acl = self.gate.filter_authorized_clauses(cred, self.search.export_security_metadata(), turn.rewritten_query)
        sresp = self.search.search(turn, acl)
        report = self.verifier.build_and_verify(turn, acl, sresp, self.dag, self.clause_map)
        return self.dossier.record_inspection_dossier(
            session_id=session_id,
            inspector_id=cred.inspector_id,
            as_of_date="2026-12-01",
            turn_result=turn,
            acl_decision=acl,
            search_response=sresp,
            checklist_report=report,
        )

    def test_record_and_fetch_recent_dossier_in_wal(self) -> None:
        """Persists inspection checklist dossier to SQLite WAL and retrieves newest first."""
        entry = self._create_sample_dossier("蒸汽锅炉 GL-2024-09 2.5MPa 水压试验", session_id="SES-A")
        recent = self.dossier.list_recent_dossiers(limit=5)
        self.assertEqual(len(recent), 1)
        self.assertEqual(recent[0].dossier_id, entry.dossier_id)
        self.assertEqual(recent[0].checklist_status, "VERIFIED")
        self.assertTrue(recent[0].zero_revoked_citations)

    def test_records_acl_blocked_dossier_audit_fields(self) -> None:
        """Cross-trade blocked query records acl_denied_count and cross_trade_blocked=True."""
        entry = self._create_sample_dossier("NB/T 47013.2 射线检测底片黑度", session_id="SES-BLOCK")
        self.assertTrue(entry.cross_trade_blocked)
        self.assertEqual(entry.checklist_status, "BLOCKED_ACL")
        self.assertGreaterEqual(entry.acl_denied_count, 1)

    def test_sync_epoch_hash_persists_audit_event(self) -> None:
        """Epoch hash sync updates active_config_hash and logs persistent sync event."""
        ev = self.dossier.sync_epoch_hash(
            new_config_hash="hash-rev-2",
            new_revision=2,
            action="SUPERSEDE_DOC",
            detail="TSG-21-2016 -> TSG-21-2024",
            circuit_open=False,
        )
        self.assertEqual(ev.config_hash, "hash-rev-2")
        self.assertEqual(self.dossier.active_config_hash, "hash-rev-2")
        events = self.dossier.list_epoch_events()
        self.assertEqual(events[0].config_hash, "hash-rev-2")

    def test_atomic_json_snapshot_export_contains_dossiers_and_events(self) -> None:
        """Atomic JSON export writes valid snapshot with dossiers, epoch events, and no leftover temp files."""
        self.dossier.sync_epoch_hash("hash-rev-2", 2, action="SUPERSEDE_DOC", detail="rev2")
        self._create_sample_dossier("蒸汽锅炉水压试验 2.5MPa", session_id="SES-EXP")
        out_file = Path(self._tmp.name) / "exports" / "dossier_snapshot.json"
        summary = self.dossier.export_snapshot(out_file)
        self.assertEqual(summary.exported_dossiers, 1)
        self.assertEqual(summary.exported_epoch_events, 1)
        self.assertTrue(out_file.is_file())
        loaded = json.loads(out_file.read_text(encoding="utf-8"))
        self.assertEqual(loaded["latest_config_hash"], "hash-rev-2")
        self.assertEqual(len(loaded["dossiers"]), 1)
        tmp_leftovers = list(out_file.parent.glob("*.tmp"))
        self.assertEqual(tmp_leftovers, [])

    def test_recent_dossiers_ordering_and_limit(self) -> None:
        """list_recent_dossiers honors limit and returns entries in descending creation order."""
        e1 = self._create_sample_dossier("锅炉水压试验", session_id="SES-1")
        e2 = self._create_sample_dossier("锅炉锅筒焊缝测厚", session_id="SES-2")
        e3 = self._create_sample_dossier("安全阀整定压力", session_id="SES-3")
        top2 = self.dossier.list_recent_dossiers(limit=2)
        self.assertEqual([item.dossier_id for item in top2], [e3.dossier_id, e2.dossier_id])
        self.assertNotEqual(e1.dossier_id, e2.dossier_id)

    def test_circuit_open_flag_propagates_into_dossier_payload(self) -> None:
        """Circuit open flag synced from M6 is captured inside persisted dossier payload."""
        self.dossier.sync_epoch_hash("hash-cb", 3, action="CIRCUIT_OPEN", detail="Hold", circuit_open=True)
        entry = self._create_sample_dossier("锅炉水压试验", session_id="SES-CB")
        self.assertTrue(entry.payload["circuit_open"])
        self.assertEqual(entry.epoch_revision, 3)


if __name__ == "__main__":
    unittest.main()
