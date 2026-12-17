# -*- coding: utf-8 -*-
"""Paper 4 Stage 2 Exp G0 合成検証の決定論的テスト（API なし）。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from exp_p4_g0_synthetic import SEED, render_report, run_g0  # noqa: E402


class TestExpG0Synthetic(unittest.TestCase):
    """Prop 1–5 と 3 破綻境界が固定シードで PASS すること。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.results = run_g0(trials=24, seed=SEED)

    def test_all_assertions_pass(self) -> None:
        self.assertTrue(self.results["assertions"]["all_passed"], self.results["assertions"])
        self.assertEqual(self.results["seed"], SEED)
        self.assertEqual(self.results["api_cost_usd"], 0.0)

    def test_prop_key_values(self) -> None:
        p = self.results["propositions"]
        self.assertEqual(p["prop1"]["m_star_vs_lite"], 1)
        self.assertTrue(p["prop2"]["retraction"]["alpha_px_retracted"])
        self.assertAlmostEqual(p["prop2"]["modality_escalation"]["q_star"], 0.5854, places=3)
        self.assertEqual(p["prop3"]["exchangeable_checks"]["0.05"]["n_min"], 19)
        self.assertEqual(p["prop3"]["exchangeable_checks"]["0.01"]["n_min"], 99)
        self.assertGreaterEqual(
            p["prop4"]["causal_risk_difference"], p["prop4"]["preregistered_lower_bound"]
        )
        self.assertEqual(p["prop5"]["demotion_integration"]["level_after"], "L1")
        self.assertFalse(p["prop5"]["demotion_integration"]["can_auto_decide_after_demotion"])

    def test_failure_boundaries(self) -> None:
        b = self.results["failure_boundaries"]
        self.assertEqual(b["unwritten_policy"]["auto_approvals"], 0)
        self.assertEqual(b["unwritten_policy"]["oracle_calls"], 0)
        self.assertGreaterEqual(b["high_frequency_shift"]["segments_exceeding_alpha"], 1)
        refused = {
            (row["alpha"], row["n"]): row["refused"]
            for row in b["small_sample"]["sweep"]
        }
        self.assertTrue(refused[(0.05, 18)])
        self.assertFalse(refused[(0.05, 19)])
        self.assertTrue(refused[(0.01, 98)])
        self.assertFalse(refused[(0.01, 99)])
        self.assertTrue(b["small_sample"]["gatekeeper_fail_closed_on_insufficient"])

    def test_report_renders(self) -> None:
        text = render_report(self.results)
        self.assertIn("Prop 1", text)
        self.assertIn("破綻境界", text)
        self.assertIn("PASS", text)


if __name__ == "__main__":
    unittest.main()
