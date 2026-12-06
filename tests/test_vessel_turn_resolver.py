"""Independent unit tests for M1 vessel_turn_resolver (including )."""

from __future__ import annotations

import unittest

from boiler_inspect_rag.vessel_turn_resolver import (
    DialogueTurn,
    VesselTurnResolverService,
)


class TestVesselTurnResolver(unittest.TestCase):
    def setUp(self) -> None:
        self.svc = VesselTurnResolverService()

    def test_fullwidth_mpa_emoji_offset_alignment(self) -> None:
        """Fullwidth letters, MPa units, circled digits, and emoji keep exact char & UTF-8 byte offsets."""
        raw = "⚠️检验蒸汽锅炉ＧＬ－２０２４－０９，工作压力２．５ＭＰａ，按ＴＳＧ　１１核查①"
        res = self.svc.resolve_turns(raw)
        self.assertTrue(res.alignment_verified)
        self.assertEqual(res.equipment_state.equipment_type, "boiler")
        self.assertEqual(res.equipment_state.equipment_tag, "GL-2024-09")
        self.assertAlmostEqual(res.equipment_state.pressure_mpa or 0.0, 2.5, places=4)
        self.assertGreaterEqual(len(res.anchors), 4)
        raw_bytes = raw.encode("utf-8")
        for anchor in res.anchors:
            self.assertEqual(raw[anchor.char_start : anchor.char_end], anchor.surface)
            self.assertEqual(
                raw_bytes[anchor.byte_start : anchor.byte_end].decode("utf-8"),
                anchor.surface,
            )

    def test_combining_diacritic_and_cjk_mixed_offsets(self) -> None:
        """Combining marks and mixed ASCII/CJK preserve exact slice verification."""
        raw = "e\u0301 固定式压力容器 PV-308 设计压力 16bar 适用 TSG 21"
        res = self.svc.resolve_turns(raw)
        self.assertTrue(res.alignment_verified)
        self.assertEqual(res.equipment_state.equipment_type, "pressure_vessel")
        self.assertEqual(res.equipment_state.equipment_tag, "PV-308")
        self.assertAlmostEqual(res.equipment_state.pressure_mpa or 0.0, 1.6, places=4)
        self.assertTrue(self.svc.verify_anchors(raw, res.anchors))

    def test_multiturn_anaphora_carryover_for_boiler_and_valve(self) -> None:
        """Multi-turn follow-up carries equipment tag, pressure, and medium without losing context."""
        history = [
            DialogueTurn(0, "准备定检蒸汽锅炉 GL-2024-09，工作压力 2.5MPa，介质为饱和蒸汽。"),
        ]
        res = self.svc.resolve_turns("查一下这台设备的水压试验压力和它配套安全阀校验要求", history=history)
        self.assertTrue(res.equipment_state.anaphora_resolved)
        self.assertEqual(res.equipment_state.resolved_from_turn, 0)
        self.assertEqual(res.equipment_state.equipment_tag, "GL-2024-09")
        self.assertAlmostEqual(res.equipment_state.pressure_mpa or 0.0, 2.5, places=4)
        self.assertEqual(res.equipment_state.medium, "饱和蒸汽")
        self.assertIn("GL-2024-09", res.rewritten_query)

    def test_pressure_unit_conversion_kpa_and_kgf(self) -> None:
        """Normalize kPa and kgf/cm2 pressures accurately into MPa."""
        res_kpa = self.svc.resolve_turns("安全阀整定压力 2500kPa")
        res_kgf = self.svc.resolve_turns("锅炉工作压力 10 kgf/cm²")
        self.assertAlmostEqual(res_kpa.equipment_state.pressure_mpa or 0.0, 2.5, places=4)
        self.assertAlmostEqual(res_kgf.equipment_state.pressure_mpa or 0.0, 0.9807, places=4)

    def test_explicit_new_equipment_overrides_prior_turn(self) -> None:
        """Explicit new equipment mention in current turn overrides stale history equipment."""
        history = ["先查锅炉 GL-2024-09，工作压力 2.5MPa"]
        res = self.svc.resolve_turns("再看液氨储罐 PV-308，设计压力 2.16MPa", history=history)
        self.assertEqual(res.equipment_state.equipment_type, "pressure_vessel")
        self.assertEqual(res.equipment_state.equipment_tag, "PV-308")
        self.assertAlmostEqual(res.equipment_state.pressure_mpa or 0.0, 2.16, places=4)

    def test_query_tokenization_extracts_boiler_domain_terms(self) -> None:
        """Domain tokenizer produces key pressure inspection terms for sparse retrieval."""
        res = self.svc.resolve_turns("核查锅筒纵环焊缝咬边及水压试验保压要求")
        self.assertIn("锅筒", res.query_tokens)
        self.assertIn("水压试验", res.query_tokens)
        self.assertIn("焊缝", res.query_tokens)


if __name__ == "__main__":
    unittest.main()
