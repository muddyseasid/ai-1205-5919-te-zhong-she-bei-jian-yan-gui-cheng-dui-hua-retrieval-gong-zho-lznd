"""Independent unit tests for M3 standard_supersede_dag."""

from __future__ import annotations

import unittest

from boiler_inspect_rag.core import IntervalOverlapError, SupersedeCycleError
from boiler_inspect_rag.standard_supersede_dag import (
    StandardEpochRecord,
    StandardSupersedeDagService,
)


class TestStandardSupersedeDag(unittest.TestCase):
    def setUp(self) -> None:
        self.dag = StandardSupersedeDagService()

    def test_detects_multihop_and_self_loop_cycles(self) -> None:
        """Tarjan/DFS detects both self-loops and 3-node standard supersession cycles."""
        report = self.dag.validate_graph(
            extra_edges=[
                ("TSG-A", "TSG-B"),
                ("TSG-B", "TSG-C"),
                ("TSG-C", "TSG-A"),
            ],
            raise_on_error=False,
        )
        self.assertFalse(report.valid)
        self.assertGreaterEqual(len(report.cycles), 1)
        self.assertEqual(report.cycles[0][0], report.cycles[0][-1])

        with self.assertRaises(SupersedeCycleError) as ctx:
            self.dag.validate_graph(extra_edges=[("TSG-SELF", "TSG-SELF")], raise_on_error=True)
        self.assertEqual(ctx.exception.code, "ERR_SUPERSEDE_CYCLE")

    def test_detects_overlapping_effective_intervals(self) -> None:
        """Active standards in the same family with overlapping [from, until) trigger conflict."""
        overlapping = [
            StandardEpochRecord(
                standard_id="TSG-21-2016",
                family="TSG-21",
                version="2016",
                title="旧版",
                status="ACTIVE",
                effective_from="2016-10-01",
                effective_until="2026-06-01",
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
        dag = StandardSupersedeDagService(overlapping)
        with self.assertRaises(IntervalOverlapError) as ctx:
            dag.validate_graph(raise_on_error=True)
        self.assertEqual(ctx.exception.code, "ERR_EFFECTIVE_INTERVAL_OVERLAP")

    def test_half_open_boundary_non_overlapping(self) -> None:
        """Adjacent half-open intervals [2016-10-01, 2026-01-01) and [2026-01-01, None) do not overlap."""
        adjacent = [
            StandardEpochRecord(
                standard_id="TSG-21-2016",
                family="TSG-21",
                version="2016",
                title="旧版",
                status="ACTIVE",
                effective_from="2016-10-01",
                effective_until="2026-01-01",
            ),
            StandardEpochRecord(
                standard_id="TSG-21-2024",
                family="TSG-21",
                version="2024",
                title="新版",
                status="ACTIVE",
                effective_from="2026-01-01",
                effective_until=None,
                supersedes_id="TSG-21-2016",
            ),
        ]
        dag = StandardSupersedeDagService(adjacent)
        report = dag.validate_graph(raise_on_error=True)
        self.assertTrue(report.valid)
        self.assertEqual(len(report.overlaps), 0)

    def test_superseded_standard_resolves_to_active_successor(self) -> None:
        """Resolving TSG-G0001-2012 or NBT-47013.2-2015 returns inactive and points to successor."""
        res_boiler = self.dag.resolve_standard("TSG-G0001-2012", as_of_date="2026-12-01")
        self.assertFalse(res_boiler.is_active)
        self.assertEqual(res_boiler.resolved_standard_id, "TSG-11-2020")
        self.assertEqual(res_boiler.lineage_chain, ("TSG-G0001-2012", "TSG-11-2020"))

        res_ndt = self.dag.resolve_standard("NBT-47013.2-2015", as_of_date="2026-12-01")
        self.assertFalse(res_ndt.is_active)
        self.assertEqual(res_ndt.resolved_standard_id, "NBT-47013.2-2023")

    def test_epoch_hash_change_invalidates_lineage_cache(self) -> None:
        """Syncing a new config_hash clears stale cached lineage resolutions."""
        first = self.dag.resolve_standard("TSG-21-2016", as_of_date="2026-12-01")
        self.assertTrue(first.is_active)
        self.assertGreaterEqual(self.dag.cache_size, 1)

        updated = [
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
                title="新版",
                status="ACTIVE",
                effective_from="2026-01-01",
                effective_until=None,
                supersedes_id="TSG-21-2016",
            ),
        ]
        self.dag.sync_epoch_state("new-hash-rev2", 2, updated)
        self.assertEqual(self.dag.cache_size, 0)
        second = self.dag.resolve_standard("TSG-21-2016", as_of_date="2026-12-01")
        self.assertFalse(second.is_active)
        self.assertEqual(second.resolved_standard_id, "TSG-21-2024")
        self.assertEqual(second.epoch_config_hash, "new-hash-rev2")

    def test_topological_order_places_predecessor_before_successor(self) -> None:
        """Topological ordering places superseded standards before their replacements."""
        report = self.dag.validate_graph()
        self.assertTrue(report.valid)
        idx_old = report.topological_order.index("TSG-G0001-2012")
        idx_new = report.topological_order.index("TSG-11-2020")
        self.assertLess(idx_old, idx_new)


if __name__ == "__main__":
    unittest.main()
