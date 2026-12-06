"""Independent unit tests for M5 evidence_span_verifier."""

from __future__ import annotations

import unittest

from boiler_inspect_rag.core import CitationGroundingError
from boiler_inspect_rag.evidence_span_verifier import (
    ChecklistStep,
    EvidenceSpanVerifierService,
)
from boiler_inspect_rag.pressure_clause_search import PressureClauseSearchService
from boiler_inspect_rag.standard_supersede_dag import StandardSupersedeDagService
from boiler_inspect_rag.trade_role_acl_gate import (
    InspectorCredential,
    TradeRoleAclGateService,
)
from boiler_inspect_rag.vessel_turn_resolver import VesselTurnResolverService


class TestEvidenceSpanVerifier(unittest.TestCase):
    def setUp(self) -> None:
        self.dag = StandardSupersedeDagService()
        self.search = PressureClauseSearchService(supersede_service=self.dag)
        self.resolver = VesselTurnResolverService()
        self.gate = TradeRoleAclGateService()
        self.verifier = EvidenceSpanVerifierService()
        self.clause_map = {
            m.clause_id: clause
            for m in self.search.export_security_metadata()
            if (clause := self.search.get_clause(m.clause_id)) is not None
        }

    def test_verified_checklist_grounds_exact_spans_and_pressure_guidance(self) -> None:
        """Sentence-by-sentence checklist grounds verbatim quote spans and computes 1.5x test pressure."""
        turn = self.resolver.resolve_turns("蒸汽锅炉 GL-2024-09 工作压力 2.5MPa 水压试验")
        cred = InspectorCredential(inspector_id="INSP-3108", certified_trades=("BOILER_PERIODIC",))
        acl = self.gate.filter_authorized_clauses(cred, self.search.export_security_metadata(), turn.rewritten_query)
        sresp = self.search.search(turn, acl)
        report = self.verifier.build_and_verify(turn, acl, sresp, self.dag, self.clause_map)
        self.assertEqual(report.status, "VERIFIED")
        self.assertTrue(report.zero_revoked_citations)
        self.assertTrue(report.zero_unauthorized_citations)
        self.assertTrue(report.all_spans_grounded)
        self.assertGreaterEqual(len(report.steps), 1)
        first = report.steps[0]
        clause_text = self.clause_map[first.clause_id].text
        self.assertEqual(clause_text[first.span_start : first.span_end], first.evidence_quote)
        self.assertEqual(
            clause_text.encode("utf-8")[first.byte_start : first.byte_end].decode("utf-8"),
            first.evidence_quote,
        )
        self.assertIn("3.75 MPa", first.pressure_note)

    def test_rejects_superseded_standard_citation_zero_tolerance(self) -> None:
        """Any injected citation referencing superseded TSG-G0001-2012 is rejected by M5."""
        cred = InspectorCredential(inspector_id="INSP-3108", certified_trades=("BOILER_PERIODIC",))
        acl = self.gate.filter_authorized_clauses(cred, self.search.export_security_metadata())
        old_clause = self.clause_map["TSGG0001-8.1.2"]
        rogue_step = ChecklistStep(
            step_no=1,
            clause_id=old_clause.clause_id,
            standard_id=old_clause.standard_id,
            section_code=old_clause.section_code,
            inspection_action=old_clause.inspection_action,
            acceptance_metric=old_clause.acceptance_metric,
            pressure_note="test",
            evidence_quote=old_clause.text,
            span_start=0,
            span_end=len(old_clause.text),
            byte_start=0,
            byte_end=len(old_clause.text.encode("utf-8")),
            calibrated_prob=0.9,
        )
        with self.assertRaises(CitationGroundingError) as ctx:
            self.verifier.verify_checklist_steps(
                [rogue_step], acl, self.dag, self.clause_map, raise_on_violation=True
            )
        self.assertEqual(ctx.exception.code, "ERR_REVOKED_STANDARD_CITATION")

    def test_rejects_unauthorized_cross_trade_citation(self) -> None:
        """Injected NDT citation under BOILER_PERIODIC credential is blocked with ERR_UNAUTHORIZED_CLAUSE_CITATION."""
        cred = InspectorCredential(inspector_id="INSP-3108", certified_trades=("BOILER_PERIODIC",))
        acl = self.gate.filter_authorized_clauses(cred, self.search.export_security_metadata())
        ndt_clause = self.clause_map["NBT47013-5.2.3"]
        rogue_step = ChecklistStep(
            step_no=1,
            clause_id=ndt_clause.clause_id,
            standard_id=ndt_clause.standard_id,
            section_code=ndt_clause.section_code,
            inspection_action=ndt_clause.inspection_action,
            acceptance_metric=ndt_clause.acceptance_metric,
            pressure_note="test",
            evidence_quote=ndt_clause.text,
            span_start=0,
            span_end=len(ndt_clause.text),
            byte_start=0,
            byte_end=len(ndt_clause.text.encode("utf-8")),
            calibrated_prob=0.8,
        )
        report = self.verifier.verify_checklist_steps(
            [rogue_step], acl, self.dag, self.clause_map, raise_on_violation=False
        )
        self.assertEqual(report.status, "VERIFICATION_FAILED")
        self.assertFalse(report.zero_unauthorized_citations)
        self.assertEqual(report.rejections[0].reason_code, "ERR_UNAUTHORIZED_CLAUSE_CITATION")

    def test_rejects_corrupted_span_offsets(self) -> None:
        """Corrupted character/byte offsets fail exact span grounding check."""
        cred = InspectorCredential(inspector_id="INSP-3108", certified_trades=("BOILER_PERIODIC",))
        acl = self.gate.filter_authorized_clauses(cred, self.search.export_security_metadata())
        valid_clause = self.clause_map["TSG11-9.2.1"]
        bad_step = ChecklistStep(
            step_no=1,
            clause_id=valid_clause.clause_id,
            standard_id=valid_clause.standard_id,
            section_code=valid_clause.section_code,
            inspection_action=valid_clause.inspection_action,
            acceptance_metric=valid_clause.acceptance_metric,
            pressure_note="test",
            evidence_quote="篡改后的假引文",
            span_start=0,
            span_end=7,
            byte_start=0,
            byte_end=21,
            calibrated_prob=0.8,
        )
        report = self.verifier.verify_checklist_steps(
            [bad_step], acl, self.dag, self.clause_map, raise_on_violation=False
        )
        self.assertFalse(report.all_spans_grounded)
        self.assertEqual(report.rejections[0].reason_code, "ERR_SPAN_GROUNDING_MISMATCH")

    def test_cross_trade_intent_blocks_checklist_output(self) -> None:
        """When ACL detects cross-trade NDT intent, checklist returns BLOCKED_ACL with zero steps."""
        turn = self.resolver.resolve_turns("NB/T 47013.2射线检测AB级底片黑度与透照厚度比K值")
        cred = InspectorCredential(inspector_id="INSP-3108", certified_trades=("BOILER_PERIODIC",))
        acl = self.gate.filter_authorized_clauses(cred, self.search.export_security_metadata(), turn.rewritten_query)
        sresp = self.search.search(turn, acl)
        report = self.verifier.build_and_verify(turn, acl, sresp, self.dag, self.clause_map)
        self.assertEqual(report.status, "BLOCKED_ACL")
        self.assertEqual(report.steps, ())

    def test_ood_search_response_yields_abstain_checklist(self) -> None:
        """OOD search response converts cleanly to OOD_ABSTAIN checklist status."""
        turn = self.resolver.resolve_turns("明天加密货币行情分析与期货合约保证金")
        cred = InspectorCredential(inspector_id="INSP-3108", certified_trades=("BOILER_PERIODIC",))
        acl = self.gate.filter_authorized_clauses(cred, self.search.export_security_metadata(), turn.rewritten_query)
        sresp = self.search.search(turn, acl)
        report = self.verifier.build_and_verify(turn, acl, sresp, self.dag, self.clause_map)
        self.assertEqual(report.status, "OOD_ABSTAIN")
        self.assertEqual(report.steps, ())


if __name__ == "__main__":
    unittest.main()
