"""Phase 5 Core 3 モジュール（decision_sort / decision_filing / criterion_elicitor）の単体テスト。"""

from __future__ import annotations

import math
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict

from systemone_pathfinder.akinator import Hypothesis
from systemone_pathfinder.client import MockDecisionClient
from systemone_pathfinder.criterion_elicitor import CriterionElicitor
from systemone_pathfinder.decision_filing import DecisionFiler, FolderTreeAdapter, FolderView
from systemone_pathfinder.decision_sort import (
    DecisionSorter,
    PairwiseEdge,
    SortItem,
    SortPlan,
    bradley_terry_mm,
    hodge_rank,
    kendall_tau,
    spearman_rho,
)


class TestDecisionSort(unittest.TestCase):
    """HodgeRank, Bradley-Terry, Multi-Pivot Sort, Progressive Context の検証。"""

    def test_transitive_graph_curl_zero_and_perfect_tau(self) -> None:
        """完全推移グラフで CurlRatio < 1e-6 かつ Kendall's tau == 1.0。"""
        true_scores = [4.0, 2.0, 0.0, -2.0, -4.0]
        edges = []
        for i in range(5):
            for j in range(i + 1, 5):
                diff = true_scores[i] - true_scores[j]
                p = 1.0 / (1.0 + math.exp(-diff))
                edges.append(PairwiseEdge(i=i, j=j, prob_i_before_j=p, log_odds=diff))

        analysis = hodge_rank(5, edges)
        self.assertLess(analysis.curl_ratio, 1e-6)

        item_ids = [f"doc_{i}" for i in range(5)]
        pred_order = [
            item_ids[i]
            for i in sorted(range(5), key=lambda idx: analysis.scores[idx], reverse=True)
        ]
        self.assertAlmostEqual(kendall_tau(item_ids, pred_order), 1.0, places=9)
        self.assertAlmostEqual(spearman_rho(item_ids, pred_order), 1.0, places=9)

        bt_scores = bradley_terry_mm(5, edges)
        bt_order = [
            item_ids[i]
            for i in sorted(range(5), key=lambda idx: bt_scores[idx], reverse=True)
        ]
        self.assertAlmostEqual(kendall_tau(item_ids, bt_order), 1.0, places=9)

    def test_three_cycle_curl_ratio_one(self) -> None:
        """3要素完全循環 (A > B > C > A) で CurlRatio == 1.0。"""
        p = 0.9
        y = math.log(p / (1.0 - p))
        edges = [
            PairwiseEdge(i=0, j=1, prob_i_before_j=p, log_odds=y),
            PairwiseEdge(i=1, j=2, prob_i_before_j=p, log_odds=y),
            PairwiseEdge(i=2, j=0, prob_i_before_j=p, log_odds=y),
        ]
        analysis = hodge_rank(3, edges)
        self.assertAlmostEqual(analysis.curl_ratio, 1.0, places=6)

    def test_multi_pivot_sort_progressive_context_and_budget(self) -> None:
        """Multi-Pivot ソート、Progressive Context エスカレーション、to_dict 契約を検証。"""
        items = [
            SortItem(
                item_id=f"item_{idx:02d}",
                title=f"Doc {idx:02d}",
                preview_text=f"ambiguous preview" if idx in (4, 5) else f"rank={idx:02d}",
                full_text=f"rank={idx:02d} detailed full context",
            )
            for idx in range(15)
        ]

        import re

        def scorer(state: str, q_spec: Dict[str, Any]) -> Dict[str, Any]:
            inst = str(q_spec.get("instructions", ""))
            m = re.findall(r"Doc (\d+)", inst)
            if len(m) >= 2:
                a_rank, b_rank = int(m[0]), int(m[1])
                if "Full Context" not in state and {a_rank, b_rank} == {4, 5}:
                    return {"probability": 0.50}
                p = 0.95 if a_rank < b_rank else 0.05
                return {"probability": p}
            return {"probability": 0.5}

        client = MockDecisionClient(scorer=scorer)
        sorter = DecisionSorter(client=client, max_api_calls=200, leaf_size=4, num_pivots=3, seed=42)
        plan = sorter.sort(items, criterion="Sort by rank ascending")

        true_order = [f"item_{idx:02d}" for idx in range(15)]
        self.assertGreaterEqual(kendall_tau(true_order, plan.ordered_ids), 0.90)
        self.assertGreaterEqual(plan.stage2_escalations, 1)
        self.assertLessEqual(plan.api_calls, 200)

        payload = plan.to_dict()
        self.assertEqual(payload["schema_version"], "1.0")
        self.assertEqual(payload["task_type"], "decision_sort")
        self.assertEqual(len(payload["plan"]), 15)


class TestDecisionFiling(unittest.TestCase):
    """FolderTreeAdapter と DecisionFiler の Open-Set 棄却・非破壊性検証。"""

    def test_open_set_rejection_and_non_destructive_dry_run(self) -> None:
        """既存フォルダを assign、低確率負例を reject_open_set と判定し実ファイルを移動しない。"""
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "finance").mkdir()
            (root / "finance" / "q1_budget.txt").write_text("Q1 budget report revenue", encoding="utf-8")
            (root / "engineering").mkdir()
            (root / "engineering" / "api_spec.txt").write_text("REST API endpoint schema", encoding="utf-8")
            (root / "inbox_file.txt").write_text("Q2 budget revenue forecast", encoding="utf-8")

            adapter = FolderTreeAdapter.from_filesystem(root, view_mode="view_b_folder_summary")

            def scorer(state: str, q_spec: Dict[str, Any]) -> Dict[str, Any]:
                q_type = q_spec.get("type", "choice")
                if q_type == "choice":
                    criteria = q_spec.get("criteria", {})
                    probs = {}
                    for k, desc in criteria.items():
                        if "budget" in state.lower() and "finance" in desc.lower():
                            probs[k] = 0.85
                        elif "api" in state.lower() and "engineering" in desc.lower():
                            probs[k] = 0.85
                        else:
                            probs[k] = 0.15
                    total = sum(probs.values()) or 1.0
                    norm = {k: v / total for k, v in probs.items()}
                    best = max(norm, key=norm.get)
                    return {"choice": best, "probabilities": norm}

                # noul
                inst = str(q_spec.get("instructions", "")).lower()
                state_l = state.lower()
                if "cooking recipe" in state_l or "alien" in state_l:
                    return {"probability": 0.05}
                if "finance" in inst and "budget" in state_l:
                    return {"probability": 0.90}
                if "engineering" in inst and "api" in state_l:
                    return {"probability": 0.90}
                return {"probability": 0.10}

            client = MockDecisionClient(scorer=scorer)
            filer = DecisionFiler(
                client=client,
                adapter=adapter,
                top_m=2,
                tau_accept=0.65,
                tau_reject=0.40,
                dynamic_view_update=True,
                two_layer=True,
            )

            items = [
                SortItem(
                    item_id="doc_finance",
                    title="q2_budget.txt",
                    preview_text="Q2 budget revenue forecast",
                    full_text="Q2 budget revenue forecast",
                ),
                SortItem(
                    item_id="doc_ood",
                    title="pasta.txt",
                    preview_text="cooking recipe for pasta carbonara",
                    full_text="cooking recipe for pasta carbonara",
                ),
            ]
            plan = filer.file_items(items, root_id=str(root), criterion="Organize by department")

            self.assertEqual(len(plan.actions), 2)
            self.assertEqual(plan.actions[0].decision, "assign")
            self.assertTrue(str(plan.actions[0].target_folder_id).endswith("finance"))
            self.assertEqual(plan.actions[1].decision, "reject_open_set")
            self.assertIsNone(plan.actions[1].target_folder_id)

            # 実ファイルシステムが変更されていないことを確認
            self.assertTrue((root / "inbox_file.txt").exists())
            self.assertTrue((root / "finance" / "q1_budget.txt").exists())

            payload = plan.to_dict()
            self.assertEqual(payload["schema_version"], "1.0")
            self.assertEqual(payload["task_type"], "decision_filing")
            self.assertTrue(payload["confidence_warning"])

    def test_anonymized_folder_view_a_vs_view_b(self) -> None:
        """匿名化モードで View A はフォルダ名を隠蔽し、View B は配下ファイル要約を保持する。"""
        v_folders = {
            "root": FolderView("root", "root", (), (), "view_b_folder_summary"),
            "f_fin": FolderView("f_fin", "finance", ("budget.xlsx",), ("Q1 revenue",), "view_b_folder_summary"),
        }
        v_children = {"root": ["f_fin"]}

        adapter_a = FolderTreeAdapter(
            view_mode="view_a_name_only",
            anonymize=True,
            virtual_folders=v_folders,
            virtual_children=v_children,
            leaf_ids={"f_fin"},
        )
        adapter_b = FolderTreeAdapter(
            view_mode="view_b_folder_summary",
            anonymize=True,
            virtual_folders=v_folders,
            virtual_children=v_children,
            leaf_ids={"f_fin"},
        )

        node_a = adapter_a.get_node("f_fin")
        node_b = adapter_b.get_node("f_fin")
        self.assertTrue(node_a.label.startswith("dir_"))
        self.assertNotIn("budget.xlsx", node_a.summary)
        self.assertTrue(node_b.label.startswith("dir_"))
        self.assertIn("budget.xlsx", node_b.summary)
        self.assertIn("Q1 revenue", node_b.summary)


class TestCriterionElicitor(unittest.TestCase):
    """CriterionElicitor（Akinator ラッパー + Active Tie-Break）の検証。"""

    def test_elicit_converges_to_true_criterion(self) -> None:
        """合成オラクルで正しく潜在基準を特定し、Active Tie-Break が機能する。"""
        hypotheses = [
            Hypothesis("chronological", "Sort by chronological order (oldest first)"),
            Hypothesis("urgency", "Sort by urgency (most urgent first)"),
            Hypothesis("readability", "Sort by readability (easiest first)"),
            Hypothesis("length", "Sort by document length (shortest first)"),
        ]
        items = [
            SortItem("d1", "Doc 1", "old urgent easy short", "old urgent easy short"),
            SortItem("d2", "Doc 2", "new low_urgency hard long", "new low_urgency hard long"),
            SortItem("d3", "Doc 3", "mid urgent hard short", "mid urgent hard short"),
            SortItem("d4", "Doc 4", "old low_urgency easy long", "old low_urgency easy long"),
        ]
        questions = [
            "Should 'Doc 1' (old) come BEFORE 'Doc 2' (new)?",
            "Should 'Doc 1' (urgent) come BEFORE 'Doc 4' (low_urgency)?",
            "Should 'Doc 3' (hard) come BEFORE 'Doc 4' (easy)?",
            "Should 'Doc 1' (short) come BEFORE 'Doc 2' (long)?",
        ]

        # 正解基準: urgency
        truth_map = {
            "chronological": [True, False, False, True],
            "urgency": [True, True, False, True],
            "readability": [True, False, False, True],
            "length": [True, False, True, True],
        }
        # より識別性の高い質問マトリクス
        questions = [
            "Q_chrono: old before new?",
            "Q_urgency: urgent before low_urgency?",
            "Q_read: easy before hard?",
            "Q_len: short before long?",
        ]
        hyp_profiles = {
            "chronological": {"Q_chrono": 0.95, "Q_urgency": 0.1, "Q_read": 0.1, "Q_len": 0.1},
            "urgency": {"Q_chrono": 0.1, "Q_urgency": 0.95, "Q_read": 0.1, "Q_len": 0.1},
            "readability": {"Q_chrono": 0.1, "Q_urgency": 0.1, "Q_read": 0.95, "Q_len": 0.1},
            "length": {"Q_chrono": 0.1, "Q_urgency": 0.1, "Q_read": 0.1, "Q_len": 0.95},
        }

        def scorer(state: str, q_spec: Dict[str, Any]) -> Dict[str, Any]:
            hyp_id = next((h.hyp_id for h in hypotheses if h.hyp_id in state), "chronological")
            inst = str(q_spec.get("instructions", ""))
            for q_key, prob in hyp_profiles[hyp_id].items():
                if q_key in inst:
                    return {"probability": prob}
            return {"probability": 0.5}

        client = MockDecisionClient(scorer=scorer)
        elicitor = CriterionElicitor(client=client, stop_confidence=0.80)

        # 真の基準は urgency
        def oracle_fn(q: str) -> bool:
            return "Q_urgency" in q

        res = elicitor.elicit(
            hypotheses=hypotheses,
            items=items,
            oracle_fn=oracle_fn,
            candidate_questions=questions,
            max_questions=4,
        )
        self.assertEqual(res.identified_hypothesis.hyp_id, "urgency")
        self.assertTrue(res.akinator_result.converged)
        self.assertLessEqual(res.akinator_result.questions_asked, 4)

        # Active Tie-Break テスト: 3要素循環エッジに対して 1 問で CurlRatio を下げる
        cycle_items = items[:3]
        y = math.log(0.9 / 0.1)
        cycle_edges = [
            PairwiseEdge(0, 1, 0.9, y),
            PairwiseEdge(1, 2, 0.9, y),
            PairwiseEdge(2, 0, 0.9, y),
        ]
        cycle_analysis = hodge_rank(3, cycle_edges)
        dummy_plan = SortPlan(
            ordered_ids=[it.item_id for it in cycle_items],
            scores={it.item_id: cycle_analysis.scores[idx] for idx, it in enumerate(cycle_items)},
            curl_ratio=cycle_analysis.curl_ratio,
            ambiguous_pairs=[(cycle_items[0].item_id, cycle_items[1].item_id, 0.9)],
            api_calls=3,
            rtt_rounds=1,
            stage2_escalations=0,
            total_latency_ms=1.0,
            total_input_tokens=0,
            total_output_tokens=0,
            criterion_summary="urgency",
        )
        self.assertAlmostEqual(dummy_plan.curl_ratio, 1.0, places=5)

        fixed_plan = elicitor.active_tie_break(
            dummy_plan,
            cycle_items,
            cycle_edges,
            oracle_fn=lambda q: True,
        )
        self.assertLess(fixed_plan.curl_ratio, dummy_plan.curl_ratio)


if __name__ == "__main__":
    unittest.main()
