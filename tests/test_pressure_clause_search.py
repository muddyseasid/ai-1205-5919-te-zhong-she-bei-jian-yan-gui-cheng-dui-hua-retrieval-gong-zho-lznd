"""Independent unit tests for M4 pressure_clause_search."""

from __future__ import annotations

import math
import unittest

from boiler_inspect_rag.pressure_clause_search import PressureClauseSearchService
from boiler_inspect_rag.pressure_clause_search.clause_ranker import (
    decimal_reference_softmax,
    expected_calibration_error,
    fit_temperature_scaler,
    stable_softmax,
)
from boiler_inspect_rag.standard_supersede_dag import (
    StandardEpochRecord,
    StandardSupersedeDagService,
)
from boiler_inspect_rag.trade_role_acl_gate import (
    InspectorCredential,
    TradeRoleAclGateService,
)
from boiler_inspect_rag.vessel_turn_resolver import VesselTurnResolverService


class TestPressureClauseSearch(unittest.TestCase):
    def setUp(self) -> None:
        self.dag = StandardSupersedeDagService()
        self.search = PressureClauseSearchService(supersede_service=self.dag)
        self.resolver = VesselTurnResolverService()
        self.gate = TradeRoleAclGateService()

    def test_extreme_logits_softmax_numerical_stability(self) -> None:
        """Logits of ±500 produce finite probabilities matching Decimal reference within 1e-6."""
        extreme = [500.0, 498.5, 497.0, -500.0]
        probs = stable_softmax(extreme, temperature=1.0)
        ref = decimal_reference_softmax(extreme, temperature=1.0)
        self.assertEqual(len(probs), len(extreme))
        self.assertAlmostEqual(sum(probs), 1.0, places=9)
        for p, r in zip(probs, ref):
            self.assertFalse(math.isnan(p) or math.isinf(p))
            self.assertLess(abs(p - r), 1e-6)

    def test_empty_authorized_corpus_no_zero_division(self) -> None:
        """Empty authorized set and empty positive relevance buckets return safe status without 0/0."""
        turn = self.resolver.resolve_turns("锅炉水压试验压力倍数")
        expired = InspectorCredential(
            inspector_id="INSP-EXPIRED",
            certified_trades=("BOILER_PERIODIC",),
            valid_until="2020-01-01",
        )
        acl = self.gate.filter_authorized_clauses(
            expired, self.search.export_security_metadata(), as_of_date="2026-12-01"
        )
        resp = self.search.search(turn, acl, as_of_date="2026-12-01")
        self.assertEqual(resp.status, "EMPTY_AUTHORIZED_CORPUS")
        self.assertEqual(resp.reason_code, "NO_AUTHORIZED_ACTIVE_CLAUSES")
        self.assertEqual(resp.hits, ())

        metrics = self.search.evaluate_batch(
            ranked_ids_per_query=[["TSG11-9.2.1"], []],
            relevant_sets_per_query=[[], []],
        )
        self.assertEqual(metrics.ndcg_at_k, 0.0)
        self.assertEqual(metrics.mrr, 0.0)
        self.assertEqual(metrics.empty_positive_buckets, 2)

    def test_ood_query_rejected_via_free_energy(self) -> None:
        """Out-of-domain finance/crypto query triggers free-energy OOD rejection."""
        turn = self.resolver.resolve_turns("请预测明天纳斯达克科技股指数涨跌幅以及加密货币永续合约资金费率")
        cred = InspectorCredential(
            inspector_id="INSP-3108",
            certified_trades=("BOILER_PERIODIC",),
        )
        acl = self.gate.filter_authorized_clauses(
            cred, self.search.export_security_metadata(), query_text=turn.rewritten_query
        )
        resp = self.search.search(turn, acl, as_of_date="2026-12-01")
        self.assertTrue(resp.is_ood_rejected)
        self.assertEqual(resp.status, "OOD_REJECTED")
        self.assertEqual(resp.reason_code, "ERR_OOD_QUERY_REJECTED")
        self.assertEqual(resp.hits, ())

    def test_temperature_scaling_reduces_ece(self) -> None:
        """Temperature scaling calibration lowers ECE on overconfident logits."""
        logits_rows = [
            [4.5, 0.2, -1.0],
            [4.0, 0.5, -1.0],
            [0.2, 4.2, -1.0],
            [3.8, 0.8, -1.0],
        ]
        labels = [0, 1, 1, 1]
        raw_confs = [max(stable_softmax(r, 0.5)) for r in logits_rows]
        raw_correct = [1 if stable_softmax(r, 0.5).index(max(stable_softmax(r, 0.5))) == y else 0 for r, y in zip(logits_rows, labels)]
        ece_before = expected_calibration_error(raw_confs, raw_correct)

        best_t = fit_temperature_scaler(logits_rows, labels, candidates=(0.5, 1.0, 1.5, 2.5, 4.0))
        cal_confs = [max(stable_softmax(r, best_t)) for r in logits_rows]
        cal_correct = [1 if stable_softmax(r, best_t).index(max(stable_softmax(r, best_t))) == y else 0 for r, y in zip(logits_rows, labels)]
        ece_after = expected_calibration_error(cal_confs, cal_correct)
        self.assertLessEqual(ece_after, ece_before)

    def test_search_cache_invalidates_on_epoch_hash_change(self) -> None:
        """Changing epoch config_hash invalidates cached search hits for superseded standards."""
        turn = self.resolver.resolve_turns("固定式压力容器耐压试验压力系数和保压时间")
        cred = InspectorCredential(
            inspector_id="INSP-4205",
            certified_trades=("VESSEL_COMPREHENSIVE",),
        )
        acl = self.gate.filter_authorized_clauses(
            cred, self.search.export_security_metadata(), query_text=turn.rewritten_query
        )
        first = self.search.search(turn, acl, as_of_date="2026-12-01")
        self.assertEqual(first.status, "OK")
        self.assertEqual(first.hits[0].clause.standard_id, "TSG-21-2016")

        cached = self.search.search(turn, acl, as_of_date="2026-12-01")
        self.assertTrue(cached.cache_hit)

        # Simulate epoch transition: TSG-21-2016 superseded by TSG-21-2024
        new_records = [
            StandardEpochRecord(
                standard_id="TSG-21-2016",
                family="TSG-21",
                version="2016",
                title="旧版",
                status="SUPERSEDED",
                effective_from="2016-10-01",
                effective_until="2026-01-01",
            ),
            StandardEpochRecord(
                standard_id="TSG-21-2024",
                family="TSG-21",
                version="2024",
                title="修订版",
                status="ACTIVE",
                effective_from="2026-01-01",
                effective_until=None,
                supersedes_id="TSG-21-2016",
            ),
        ]
        self.dag.sync_epoch_state("epoch-rev-2-hash", 2, new_records)
        self.search.sync_epoch_hash("epoch-rev-2-hash", 2)
        self.assertEqual(self.search.cache_size, 0)

        after = self.search.search(turn, acl, as_of_date="2026-12-01")
        self.assertFalse(after.cache_hit)
        self.assertEqual(after.hits[0].clause.standard_id, "TSG-21-2024")
        self.assertIn("TSG21-8.3.2", after.filtered_out_revoked)

    def test_hybrid_search_ranks_boiler_hydraulic_test_first(self) -> None:
        """In-domain boiler hydraulic pressure query ranks TSG11-9.2.1 first and excludes superseded TSG-G0001."""
        turn = self.resolver.resolve_turns("额定蒸汽压力2.5MPa蒸汽锅炉水压试验压力倍数")
        cred = InspectorCredential(
            inspector_id="INSP-3108",
            certified_trades=("BOILER_PERIODIC",),
        )
        acl = self.gate.filter_authorized_clauses(
            cred, self.search.export_security_metadata(), query_text=turn.rewritten_query
        )
        resp = self.search.search(turn, acl, as_of_date="2026-12-01")
        self.assertEqual(resp.status, "OK")
        self.assertEqual(resp.hits[0].clause.clause_id, "TSG11-9.2.1")
        self.assertIn("TSGG0001-8.1.2", resp.filtered_out_revoked)


if __name__ == "__main__":
    unittest.main()
