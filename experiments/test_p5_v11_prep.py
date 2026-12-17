# -*- coding: utf-8 -*-
"""Paper 5 v1.1 準備テスト: 葉限定 SPRT・R2 語彙リーク 0・dev/test SHA-256 分離・較正補助。"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "experiments"))

from exp_p5_v11_revision import (  # noqa: E402
    DATA_DIR,
    ESTIMATE_JSON,
    LEAK_JSON,
    apply_threshold_rule,
    calibrate_thresholds,
    exact_binomial_lower_p,
    verify_v10_hashes,
)
from p5_v11_media_generator import FORBIDDEN_LEAK_PATTERN  # noqa: E402
from systemone_pathfinder.client import MockDecisionClient  # noqa: E402
from systemone_pathfinder.sprt import SPRTMonitor  # noqa: E402
from systemone_pathfinder.tree_search import Pathfinder, TreeNode  # noqa: E402


class _FixedTreeAdapter:
    def __init__(self, labels: List[str], target_label: str | None = None) -> None:
        self._labels = labels
        self._nodes = {"root": TreeNode("root", "root", "root", False)}
        for lab in labels:
            self._nodes[lab] = TreeNode(lab, lab, f"summary {lab}", True)
        self._target_label = target_label

    def get_node(self, node_id: str) -> TreeNode:
        return self._nodes[node_id]

    def get_children(self, node_id: str) -> List[TreeNode]:
        if node_id != "root":
            return []
        return [self._nodes[lab] for lab in self._labels]

    def read_leaf_content(self, node_id: str, max_chars: int = 3000) -> str:
        return f"content for {node_id}"


def _scorer(target_label: str | None):
    def scorer(state: str, q_spec: Dict[str, Any]) -> Dict[str, Any]:
        if q_spec.get("type") == "choice":
            crit = q_spec.get("criteria", {})
            return {"probabilities": {k: 1.0 / max(1, len(crit)) for k in crit}}
        if target_label is not None and f"Document: {target_label}" in state:
            return {"noul": 0.95}
        return {"noul": 0.02}
    return scorer


class TestV11LeafOnlySPRT(unittest.TestCase):
    """R3: 葉限定 SPRT と最小観測数による正例 Recall 維持・負例削減の検証。"""

    def test_min_observations_preserves_target_within_first_four_leaves(self) -> None:
        labels = [f"leaf_{i}" for i in range(6)]
        adapter = _FixedTreeAdapter(labels, target_label="leaf_2")
        sprt = SPRTMonitor(theta0=0.15, theta1=0.50, alpha=0.01, beta=0.05, mode="beta_density")
        finder = Pathfinder(
            client=MockDecisionClient(scorer=_scorer("leaf_2")),
            adapter=adapter, stop_threshold=0.75, max_leaf_checks=6,
            sprt_monitor=sprt, sprt_leaf_only=True, sprt_min_observations=4,
        )
        res = finder.search("find target", "root", top_k=1)
        self.assertEqual(len(res.targets), 1)
        self.assertEqual(res.targets[0].node.label, "leaf_2")
        self.assertFalse(res.stopped_by_sprt)
        self.assertEqual(res.leaf_checks, 3)

    def test_legacy_single_observation_stops_early(self) -> None:
        labels = [f"leaf_{i}" for i in range(6)]
        adapter = _FixedTreeAdapter(labels, target_label="leaf_2")
        sprt = SPRTMonitor(theta0=0.15, theta1=0.50, alpha=0.01, beta=0.05, mode="beta_density")
        finder = Pathfinder(
            client=MockDecisionClient(scorer=_scorer("leaf_2")),
            adapter=adapter, stop_threshold=0.75, max_leaf_checks=6,
            sprt_monitor=sprt, sprt_leaf_only=True, sprt_min_observations=1,
        )
        res = finder.search("find target", "root", top_k=1)
        self.assertTrue(res.stopped_by_sprt)
        self.assertEqual(len(res.targets), 0)
        self.assertEqual(res.leaf_checks, 1)

    def test_negative_stops_at_min_observations(self) -> None:
        labels = [f"leaf_{i}" for i in range(10)]
        adapter = _FixedTreeAdapter(labels)
        sprt = SPRTMonitor(theta0=0.05, theta1=0.55, alpha=0.01, beta=0.05, mode="beta_density")
        finder = Pathfinder(
            client=MockDecisionClient(scorer=_scorer(None)),
            adapter=adapter, stop_threshold=0.60, max_leaf_checks=12,
            sprt_monitor=sprt, sprt_leaf_only=True, sprt_min_observations=4,
        )
        res = finder.search("no such topic", "root", top_k=1)
        self.assertTrue(res.stopped_by_sprt)
        self.assertEqual(res.leaf_checks, 4)

    def test_invalid_min_observations_rejected(self) -> None:
        with self.assertRaises(ValueError):
            Pathfinder(client=MockDecisionClient(), adapter=_FixedTreeAdapter(["a"]), sprt_min_observations=0)


class TestV11CalibrationHelpers(unittest.TestCase):
    """R1 較正規則・R2 二項検定・R4 Luna 能力反映の純関数テスト。"""

    def test_luna_capabilities_reflect_r4_diagnosis(self) -> None:
        from systemone_pathfinder.capabilities import infer_model_capabilities

        caps = infer_model_capabilities("systemone", "gpt-6-luna-decision", "https://opencode.ai/inference/go/systemone")
        self.assertEqual(caps.modalities, ("text", "image"))
        self.assertNotIn("pdf", caps.modalities)
        self.assertEqual(caps.min_image_long_edge_px, 1024)
        self.assertIn("1024", caps.notes)
        self.assertIn("HTTP 400", caps.notes)

    def test_calibrate_thresholds_maximizes_id_with_zero_ood(self) -> None:
        items = [
            {"id": "id1", "truth": "id", "target_folder": "receipts"},
            {"id": "id2", "truth": "id", "target_folder": "invoices"},
            {"id": "id3", "truth": "id", "target_folder": "ui_screens"},
            {"id": "id4", "truth": "id", "target_folder": "diagrams"},
            {"id": "ood1", "truth": "ood"},
            {"id": "ood2", "truth": "ood"},
        ]
        probs = {
            "id1": {"receipts": 0.93, "invoices": 0.02, "ui_screens": 0.02, "diagrams": 0.02},
            "id2": {"receipts": 0.05, "invoices": 0.88, "ui_screens": 0.03, "diagrams": 0.03},
            "id3": {"receipts": 0.02, "invoices": 0.02, "ui_screens": 0.80, "diagrams": 0.05},
            "id4": {"receipts": 0.02, "invoices": 0.02, "ui_screens": 0.02, "diagrams": 0.76},
            "ood1": {"receipts": 0.22, "invoices": 0.2, "ui_screens": 0.18, "diagrams": 0.1},
            "ood2": {"receipts": 0.05, "invoices": 0.24, "ui_screens": 0.1, "diagrams": 0.08},
        }
        cal = calibrate_thresholds(probs, items)
        self.assertEqual(cal["dev_ood_misplaced"], 0)
        self.assertEqual(cal["dev_id_correct"], 4)
        self.assertGreater(cal["tau_accept"], 0.24)
        self.assertLessEqual(cal["tau_accept"], 0.76)
        decision, folder, _ = apply_threshold_rule(probs["id4"], cal["tau_accept"], cal["tau_reject"])
        self.assertEqual((decision, folder), ("assign", "diagrams"))

    def test_exact_binomial_lower_tail(self) -> None:
        p_hi = exact_binomial_lower_p(20, 20, 0.60)
        self.assertAlmostEqual(p_hi, 1.0, places=9)
        p_lo = exact_binomial_lower_p(0, 20, 0.60)
        self.assertLess(p_lo, 0.001)
        p_mid = exact_binomial_lower_p(10, 20, 0.60)
        self.assertGreater(p_mid, 0.1)


@unittest.skipUnless((DATA_DIR / "manifest.json").exists(), "p5_v11 data not generated")
class TestV11GeneratedStimuli(unittest.TestCase):
    """生成済み v1.1 データのリークゼロ・SHA-256 分離・v1.0 保持テスト。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.manifest = json.loads((DATA_DIR / "manifest.json").read_text(encoding="utf-8"))

    def test_leak_check_zero_and_dev_test_disjoint(self) -> None:
        leak = json.loads(LEAK_JSON.read_text(encoding="utf-8"))
        self.assertTrue(leak["passed"])
        self.assertEqual(leak["sha256_overlap_count"], 0)
        self.assertEqual(leak["dev_vs_expanded_overlap_count"], 0)
        self.assertEqual(leak["dev_vs_samples_overlap_count"], 0)
        self.assertEqual(leak["dev_sha256_count"], 30)
        self.assertEqual(leak["expanded_sha256_count"], 60)

    def test_r2_stimulus_has_zero_lexical_leak_and_one_digit_difference(self) -> None:
        pairs = self.manifest["r2"]["pairs"]
        self.assertEqual(len(pairs), 20)
        for p in pairs:
            texts = list(p["text_lines_a"]) + list(p["text_lines_b"])
            texts += [str(v) for k, v in p.items() if k not in ("text_lines_a", "text_lines_b")]
            texts += [p["a"], p["b"]]
            for t in texts:
                self.assertIsNone(FORBIDDEN_LEAK_PATTERN.search(str(t)), f"leak in {p['pair_id']}: {t!r}")
            sa, sb = f"{p['value_a']:03d}", f"{p['value_b']:03d}"
            self.assertEqual(sum(1 for x, y in zip(sa, sb) if x != y), 1, p["pair_id"])
            self.assertNotEqual(p["date_a"], p["date_b"])
            self.assertIn(p["later"], ("A", "B"))
            self.assertTrue((DATA_DIR / p["a"]).is_file())
            self.assertTrue((DATA_DIR / p["b"]).is_file())

    def test_r3_counts_and_v10_json_unchanged(self) -> None:
        r3 = self.manifest["r3"]
        self.assertEqual(r3["n_files"], 100)
        self.assertEqual(len(r3["queries"]), 76)
        self.assertEqual(sum(1 for q in r3["queries"] if q["layer"] == "visual"), 36)
        self.assertEqual(sum(1 for q in r3["queries"] if q["layer"] == "text"), 24)
        self.assertEqual(sum(1 for q in r3["queries"] if q["layer"] == "negative"), 16)
        self.assertTrue(verify_v10_hashes()["unchanged"])

    def test_estimate_contract(self) -> None:
        if not ESTIMATE_JSON.exists():
            self.skipTest("estimate JSON not generated yet")
        est = json.loads(ESTIMATE_JSON.read_text(encoding="utf-8"))
        self.assertTrue(est["approval_required"])
        self.assertTrue(est["leak_check"]["passed"])
        self.assertTrue(est["v10_hash_check"]["unchanged"])
        self.assertLessEqual(est["estimated_cost_vertex_billable_usd"], 1.00)
        self.assertTrue(est["within_budget"])


if __name__ == "__main__":
    unittest.main()
