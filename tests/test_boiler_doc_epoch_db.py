"""Independent unit tests for M6 boiler_doc_epoch_db."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from boiler_inspect_rag.boiler_doc_epoch_db import (
    BoilerDocEpochDbService,
    EpochPublishRequest,
    EpochRollbackRequest,
)
from boiler_inspect_rag.boiler_rag_dossier import BoilerRagDossierService
from boiler_inspect_rag.core import IntervalOverlapError, StaleRevisionError
from boiler_inspect_rag.pressure_clause_search import PressureClauseSearchService
from boiler_inspect_rag.standard_supersede_dag import StandardSupersedeDagService


class TestBoilerDocEpochDb(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "epoch_test.db"
        self.dag = StandardSupersedeDagService()
        self.search = PressureClauseSearchService(supersede_service=self.dag)
        self.dossier = BoilerRagDossierService(db_path=self.db_path)
        self.epoch_db = BoilerDocEpochDbService(
            db_path=self.db_path,
            supersede_service=self.dag,
            search_service=self.search,
            dossier_service=self.dossier,
        )

    def tearDown(self) -> None:
        self.epoch_db.close()
        self.dossier.close()
        self._tmp.cleanup()

    def test_initial_seed_uses_wal_and_aligns_config_hash(self) -> None:
        """WAL database seeds revision=1 and synchronizes initial config_hash across M3/M4/M7."""
        snap = self.epoch_db.get_current_snapshot()
        self.assertEqual(snap.revision, 1)
        self.assertFalse(snap.circuit_open)
        self.assertEqual(self.dag.epoch_config_hash, snap.config_hash)
        self.assertEqual(self.search.epoch_config_hash, snap.config_hash)
        self.assertEqual(self.dossier.active_config_hash, snap.config_hash)

    def test_stale_revision_supersede_rejected_without_overwriting(self) -> None:
        """Optimistic lock rejects stale expected_revision and keeps authoritative state intact."""
        res = self.epoch_db.supersede_standard(
            EpochPublishRequest(
                old_standard_id="TSG-21-2016",
                new_standard_id="TSG-21-2024",
                expected_revision=1,
                effective_from="2026-01-01",
                reason="Initial supersede",
            )
        )
        self.assertEqual(res.new_revision, 2)

        with self.assertRaises(StaleRevisionError) as ctx:
            self.epoch_db.supersede_standard(
                EpochPublishRequest(
                    old_standard_id="TSG-11-2020",
                    new_standard_id="TSG-11-2027",
                    expected_revision=1,  # Stale! Current is 2
                    effective_from="2027-01-01",
                    reason="Stale concurrent write",
                )
            )
        self.assertEqual(ctx.exception.code, "ERR_STALE_REVISION")
        self.assertEqual(self.epoch_db.get_current_snapshot().revision, 2)

    def test_supersede_broadcasts_config_hash_to_three_modules(self) -> None:
        """Superseding a standard propagates new config_hash to M3, M4, and M7."""
        before_hash = self.epoch_db.get_current_snapshot().config_hash
        mut = self.epoch_db.supersede_standard(
            EpochPublishRequest(
                old_standard_id="TSG-21-2016",
                new_standard_id="TSG-21-2024",
                expected_revision=1,
                effective_from="2026-01-01",
            )
        )
        self.assertNotEqual(mut.new_config_hash, before_hash)
        self.assertEqual(
            set(mut.propagated_modules),
            {"standard_supersede_dag", "pressure_clause_search", "boiler_rag_dossier"},
        )
        self.assertEqual(self.dag.epoch_config_hash, mut.new_config_hash)
        self.assertEqual(self.search.epoch_config_hash, mut.new_config_hash)
        self.assertEqual(self.dossier.active_config_hash, mut.new_config_hash)
        self.assertFalse(self.dag.resolve_standard("TSG-21-2016", "2026-12-01").is_active)

    def test_rollback_restores_prior_standards_and_broadcasts_hash(self) -> None:
        """Rolling back to revision 1 restores TSG-21-2016 active state and updates config_hash."""
        rev1_hash = self.epoch_db.get_current_snapshot().config_hash
        self.epoch_db.supersede_standard(
            EpochPublishRequest(
                old_standard_id="TSG-21-2016",
                new_standard_id="TSG-21-2024",
                expected_revision=1,
                effective_from="2026-01-01",
            )
        )
        rb = self.epoch_db.rollback_to_revision(
            EpochRollbackRequest(target_revision=1, expected_revision=2, reason="Undo revision")
        )
        self.assertEqual(rb.new_revision, 3)
        self.assertEqual(rb.new_config_hash, rev1_hash)
        self.assertTrue(self.dag.resolve_standard("TSG-21-2016", "2026-12-01").is_active)

    def test_circuit_breaker_toggle_updates_hash_and_dossier_state(self) -> None:
        """Circuit breaker toggle increments revision, changes config_hash, and notifies M7."""
        mut_open = self.epoch_db.set_circuit_breaker(expected_revision=1, circuit_open=True, reason="Audit hold")
        self.assertTrue(mut_open.circuit_open)
        self.assertTrue(self.dossier.circuit_open)
        self.assertEqual(self.search.epoch_config_hash, mut_open.new_config_hash)

        mut_close = self.epoch_db.set_circuit_breaker(expected_revision=2, circuit_open=False, reason="Resume")
        self.assertFalse(mut_close.circuit_open)
        self.assertFalse(self.dossier.circuit_open)

    def test_supersede_transaction_rolls_back_on_invalid_interval(self) -> None:
        """Invalid interval (effective_from earlier than predecessor start) rolls back WAL cleanly."""
        with self.assertRaises(IntervalOverlapError):
            self.epoch_db.supersede_standard(
                EpochPublishRequest(
                    old_standard_id="TSG-11-2020",
                    new_standard_id="TSG-11-2025",
                    expected_revision=1,
                    effective_from="2020-01-01",  # Earlier than TSG-11-2020 effective_from 2021-06-01
                )
            )
        self.assertEqual(self.epoch_db.get_current_snapshot().revision, 1)


if __name__ == "__main__":
    unittest.main()
