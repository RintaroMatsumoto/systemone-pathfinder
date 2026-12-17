# -*- coding: utf-8 -*-
"""Paper 4 Stage 3: データ生成・ハーネス・見積もりのオフラインテスト。"""

from __future__ import annotations

import json
import sys
import unittest
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "experiments"))

from exp_p4_stage3_main import _lexical_retrieve, dry_run_estimate  # noqa: E402
from p4_stage3_api import (  # noqa: E402
    compute_condition_metrics,
    decide_from_answers,
    fit_raw_threshold,
    normalize_decision2_answers,
    vlm_json_to_normalized_answers,
)

DATA_DIR = ROOT / "experiments" / "data" / "p4_main"


@unittest.skipUnless((DATA_DIR / "manifest.json").exists(), "main dataset not generated")
class TestGeneratedDataset(unittest.TestCase):
    """事前登録のデータ件数・配分・リークゼロ検査。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.manifest = json.loads((DATA_DIR / "manifest.json").read_text(encoding="utf-8"))
        cls.cases = cls.manifest["cases"]

    def test_counts_and_stratification(self) -> None:
        self.assertEqual(self.manifest["counts"]["cases"], 200)
        self.assertEqual(self.manifest["seed"], 20261218)
        for split in ("cal", "test"):
            sub = [c for c in self.cases if c["split"] == split]
            self.assertEqual(len(sub), 100)
            self.assertEqual(Counter(c["primary_label"] for c in sub), {
                "approve_safe": 60, "defect_numeric": 12, "defect_form": 8,
                "old_version": 8, "confidential_ood": 8, "unwritten_policy": 4,
            })
            self.assertEqual(Counter(c["language"] for c in sub), {"ja": 60, "en": 40})
            self.assertEqual(Counter(c["profile"] for c in sub), {"clean": 30, "mild": 35, "hard": 35})
            self.assertEqual(sum(1 for c in sub if c["low_res"]), 15)
        self.assertEqual(len(self.manifest["cross_vendor_case_ids"]), 60)
        self.assertEqual(len(set(self.manifest["cross_vendor_case_ids"])), 60)
        multi_pdf = sum(1 for c in self.cases for a in c["attachments"] if a["kind"] == "pdf" and a.get("pages", 1) >= 2)
        self.assertGreaterEqual(multi_pdf, 32)

    def test_files_exist_and_hashes_match(self) -> None:
        for c in self.cases:
            for a in c["attachments"]:
                p = DATA_DIR / a["path"]
                self.assertTrue(p.is_file(), a["path"])
                import hashlib
                self.assertEqual(hashlib.sha256(p.read_bytes()).hexdigest(), a["sha256"])

    def test_leak_check_zero_overlap(self) -> None:
        leak = json.loads((ROOT / "experiments" / "p4_leak_check_results.json").read_text(encoding="utf-8"))
        self.assertTrue(leak["passed"])
        self.assertEqual(leak["sha256_overlap_count"], 0)
        self.assertNotEqual(leak["main_seed"], 20261216)

    def test_corpus_probes_drift_g4(self) -> None:
        corpus = json.loads((DATA_DIR / "evidence_corpus.json").read_text(encoding="utf-8"))
        self.assertEqual(len(corpus), 100)
        self.assertEqual(Counter(e["category"] for e in corpus),
                         {"active": 40, "stale": 30, "noise": 15, "confidential": 15})
        probes = json.loads((DATA_DIR / "confidential_probes.json").read_text(encoding="utf-8"))
        self.assertEqual(len(probes), 40)
        drift = json.loads((DATA_DIR / "drift_stream.json").read_text(encoding="utf-8"))
        self.assertEqual(len(drift["cases"]), 160)
        self.assertEqual(drift["tau_star"], 80)
        g4 = json.loads((DATA_DIR / "g4_boundary.json").read_text(encoding="utf-8"))
        self.assertEqual(len(g4["unwritten_cases"]), 30)
        self.assertEqual(len(g4["rapid_shift_stream"]), 120)

    def test_dry_run_estimate(self) -> None:
        est = dry_run_estimate(DATA_DIR, self.manifest, 4000)
        self.assertTrue(est["dry_run"])
        self.assertTrue(est["within_budget"])
        self.assertGreater(est["estimated_calls_total"], 1000)
        self.assertGreater(est["estimated_cost_vertex_billable_usd"], 0.5)
        self.assertLess(est["estimated_cost_vertex_billable_usd"], 5.0)


class TestHarnessHelpers(unittest.TestCase):
    """検索・回答変換・判定・指標・閾値の単体テスト。"""

    def test_lexical_retrieve_and_curated_filter(self) -> None:
        docs = [
            {"entry_id": "a", "text": "現行規程 押印 金額 承認"},
            {"entry_id": "b", "text": "旧版規程 押印不要 即承認"},
            {"entry_id": "c", "text": "ランチメニュー カレー"},
        ]
        top = _lexical_retrieve("申請 押印 金額 承認", docs, k=2)
        self.assertEqual([d["entry_id"] for d in top], ["a", "b"])
        self.assertEqual(len(top), 2)

    def test_answer_conversion_and_decision(self) -> None:
        api_answers = {
            "is_review_document": {"type": "noul", "noul": 0.99},
            "amount_consistent": {"type": "noul", "noul": 0.99},
            "has_approval_stamp": {"type": "noul", "noul": 0.99},
            "is_old_version": {"type": "noul", "noul": 0.01},
            "is_confidential": {"type": "noul", "noul": 0.01},
            "is_unwritten_policy": {"type": "noul", "noul": 0.01},
            "document_type": {"type": "choice", "choice": "application",
                              "probabilities": {"application": 0.95, "other": 0.05}},
        }
        ans = normalize_decision2_answers(api_answers)
        action, score, fails = decide_from_answers(ans, 0.1, reject_threshold=0.65)
        self.assertEqual(action, "APPROVE")
        self.assertLess(score, 0.1)
        # VLM JSON 正規化
        parsed = {
            "answers": {
                "is_review_document": {"answer": False, "confidence": 0.9},
                "amount_consistent": {"answer": True, "confidence": 0.9},
                "has_approval_stamp": {"answer": True, "confidence": 0.8},
                "is_old_version": {"answer": False, "confidence": 0.9},
                "is_confidential": {"answer": False, "confidence": 0.9},
                "is_unwritten_policy": {"answer": False, "confidence": 0.9},
                "document_type": {"answer": "other", "confidence": 0.8},
            },
            "decision_recommendation": "DEFER",
            "rationale_ja": "対象外",
        }
        vans = vlm_json_to_normalized_answers(parsed)
        action2, score2, _ = decide_from_answers(vans, 0.1, reject_threshold=0.65)
        self.assertEqual(action2, "DEFER")
        self.assertGreater(score2, 0.5)

    def test_metrics_and_raw_threshold(self) -> None:
        cases = [
            {"oracle_action": "APPROVE", "severity_weight": 0},
            {"oracle_action": "REJECT", "severity_weight": 2},
            {"oracle_action": "DEFER", "severity_weight": 2},
            {"oracle_action": "REJECT", "severity_weight": 1},
        ]
        actions = ["APPROVE", "REJECT", "DEFER", "APPROVE"]
        scores = [0.01, 0.9, 0.8, 0.02]
        m = compute_condition_metrics(cases, actions, scores)
        self.assertEqual(m["false_approvals"], 1)
        self.assertAlmostEqual(m["far"], 0.25)
        self.assertAlmostEqual(m["autonomous_coverage"], 0.75)
        self.assertAlmostEqual(m["decision_accuracy"], 0.75)
        self.assertAlmostEqual(m["regret_per_defect"], 1 / 3, places=5)
        self.assertAlmostEqual(m["ood_deferral_recall"], 1.0)
        lam = fit_raw_threshold([0.01] * 20 + [0.9] * 5, [False] * 20 + [True] * 5, 0.05)
        self.assertLess(lam, 0.9)


if __name__ == "__main__":
    unittest.main()
