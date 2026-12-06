"""Independent unit tests for M2 trade_role_acl_gate."""

from __future__ import annotations

import unittest

from boiler_inspect_rag.core import AclViolationError, load_sample_corpus
from boiler_inspect_rag.trade_role_acl_gate import (
    ClauseSecurityMeta,
    InspectorCredential,
    TradeRoleAclGateService,
)


def _sample_metas() -> list[ClauseSecurityMeta]:
    corpus = load_sample_corpus()["clauses"]
    return [
        ClauseSecurityMeta(
            clause_id=c["clause_id"],
            standard_id=c["standard_id"],
            allowed_trades=tuple(c["allowed_trades"]),
            security_tier=c["security_tier"],
            equipment_types=tuple(c["equipment_types"]),
        )
        for c in corpus
    ]


class TestTradeRoleAclGate(unittest.TestCase):
    def setUp(self) -> None:
        self.gate = TradeRoleAclGateService()
        self.metas = _sample_metas()

    def test_boiler_inspector_permits_boiler_and_blocks_ndt(self) -> None:
        """BOILER_PERIODIC inspector accesses TSG 11 / ZF001 clauses and is blocked from NDT RT clauses."""
        cred = InspectorCredential(
            inspector_id="INSP-3108",
            certified_trades=("BOILER_PERIODIC",),
            valid_until="2028-06-30",
            max_security_tier="INTERNAL_TECH",
        )
        decision = self.gate.filter_authorized_clauses(cred, self.metas, query_text="锅炉水压试验")
        self.assertTrue(decision.credential_valid)
        self.assertIn("TSG11-9.2.1", decision.authorized_clause_ids)
        self.assertIn("TSGZF001-4.3.1", decision.authorized_clause_ids)
        self.assertNotIn("NBT47013-5.2.3", decision.authorized_clause_ids)
        self.assertNotIn("TSG21-8.3.2", decision.authorized_clause_ids)

    def test_cross_trade_ndt_intent_explicitly_blocked_for_boiler_role(self) -> None:
        """Boiler inspector asking for NB/T 47013.2 RT film density triggers cross-trade intent block."""
        cred = InspectorCredential(
            inspector_id="INSP-3108",
            certified_trades=("BOILER_PERIODIC",),
            valid_until="2028-06-30",
            max_security_tier="INTERNAL_TECH",
        )
        decision = self.gate.filter_authorized_clauses(
            cred,
            self.metas,
            query_text="请给出NB/T 47013.2射线检测AB级底片黑度与像质计细则",
        )
        self.assertTrue(decision.cross_trade_intent_blocked)
        self.assertIn("NDT_RT_UT", decision.blocked_intent_trades)
        self.assertEqual(decision.reason_code, "ERR_CROSS_TRADE_QUERY_BLOCKED")

    def test_ndt_inspector_can_access_restricted_ndt_clauses(self) -> None:
        """NDT_RT_UT inspector with RESTRICTED_NDT tier accesses NB/T 47013.2 clauses."""
        cred = InspectorCredential(
            inspector_id="INSP-5102",
            certified_trades=("NDT_RT_UT",),
            valid_until="2027-09-15",
            max_security_tier="RESTRICTED_NDT",
        )
        decision = self.gate.filter_authorized_clauses(cred, self.metas, query_text="射线检测底片黑度")
        self.assertTrue(decision.credential_valid)
        self.assertFalse(decision.cross_trade_intent_blocked)
        self.assertIn("NBT47013-5.2.3", decision.authorized_clause_ids)

    def test_expired_credential_denies_all_clauses(self) -> None:
        """Expired inspector certificate fails pre-retrieval gate and leaves zero authorized clauses."""
        cred = InspectorCredential(
            inspector_id="INSP-9999",
            certified_trades=("BOILER_PERIODIC",),
            credential_status="ACTIVE",
            valid_until="2024-01-01",
        )
        decision = self.gate.filter_authorized_clauses(cred, self.metas, as_of_date="2026-12-01")
        self.assertFalse(decision.credential_valid)
        self.assertEqual(decision.reason_code, "ERR_CREDENTIAL_EXPIRED")
        self.assertEqual(decision.authorized_clause_ids, ())
        self.assertEqual(len(decision.denied_clauses), len(self.metas))

    def test_security_tier_cap_blocks_higher_tier_clause(self) -> None:
        """Inspector with PUBLIC_REGULATION max tier cannot access INTERNAL_TECH clauses."""
        cred = InspectorCredential(
            inspector_id="INSP-7001",
            certified_trades=("BOILER_PERIODIC",),
            max_security_tier="PUBLIC_REGULATION",
        )
        decision = self.gate.filter_authorized_clauses(cred, self.metas)
        self.assertNotIn("TSG11-9.2.1", decision.authorized_clause_ids)
        self.assertIn("TSGZF001-4.3.1", decision.authorized_clause_ids)

    def test_assert_clause_authorized_raises_on_violation(self) -> None:
        """Direct assertion raises AclViolationError for cross-trade clause access."""
        cred = InspectorCredential(
            inspector_id="INSP-4205",
            certified_trades=("VESSEL_COMPREHENSIVE",),
            max_security_tier="INTERNAL_TECH",
        )
        ndt_meta = next(m for m in self.metas if m.clause_id == "NBT47013-5.2.3")
        with self.assertRaises(AclViolationError):
            self.gate.assert_clause_authorized(cred, ndt_meta)


if __name__ == "__main__":
    unittest.main()
