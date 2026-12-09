"""Phase 6-R 査読リバリデーション修正箇所の自動検証テスト（API コスト $0）。

検証内容:
1. Task T1 / T2 / T2-Long / Exp F1 / Exp R1 でタイトル連番リークが完全ゼロであること。
2. DecisionSorter の適応 Progressive Context ゲート（短文では Stage 2=0、長文では発火＋ヘッドテール抽出）。
3. Exp F1 の日本語統一データセット上で文字 bi-gram TF-IDF ベースラインが有意な精度を出し、
   かつ柔軟パス正規化パーサが表記揺れを正しく解決できること。
4. Exp A1 の非構造化独立試行が KV ラベルを含まず、試行ごとに異なる質問集合を生成すること。
5. Exp R1 の教師なしクラスタリング（topic_id 不使用）が 20 トピックを高純度で分離できること。
"""

from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict

from experiments.exp_phase6_filing_real import (
    _resolve_folder_prediction,
    _run_keyword_tfidf_baseline,
)
from experiments.exp_phase6_prerag_e2e import cluster_docs_unsupervised
from experiments.phase6_datasets import (
    build_filing_filesystem_dataset,
    build_independent_elicitation_trial,
    build_prerag_corpus,
    build_task_t1_dataset,
    build_task_t2_dataset,
    build_task_t2_long_dataset,
)
from systemone_pathfinder.client import MockDecisionClient
from systemone_pathfinder.decision_filing import FolderTreeAdapter
from systemone_pathfinder.decision_sort import DecisionSorter, SortItem, kendall_tau


class TestPhase6RevalidationIntegrity(unittest.TestCase):
    """Phase 6-R データセットおよびアルゴリズム修正の整合性テスト。"""

    def test_no_title_rank_leak_in_sort_datasets(self) -> None:
        """Task T1 / T2 / T2-Long のファイル名に正解順位番号が含まれず辞書順と無相関であること。"""
        for builder in (build_task_t1_dataset, build_task_t2_dataset, build_task_t2_long_dataset):
            items, true_order = builder(seed=42)
            self.assertEqual(len(items), 25)
            for it in items:
                self.assertIsNone(
                    re.search(r"\d", it.title),
                    f"Digits leaked into opaque title: {it.title}",
                )
            title_sorted_ids = [it.item_id for it in sorted(items, key=lambda x: x.title)]
            tau = kendall_tau(true_order, title_sorted_ids)
            self.assertLess(abs(tau), 0.35, f"Title lexicographical order correlated with truth: tau={tau}")

    def test_t2_long_dataset_ratio_and_adaptive_gate(self) -> None:
        """短文では適応ゲートで Stage 2 が発火せず、長文では曖昧ペアのみ Stage 2 発火すること。"""
        short_items, _ = build_task_t2_dataset(seed=42)
        long_items, _ = build_task_t2_long_dataset(seed=42)

        avg_ratio = sum(len(it.full_text) / max(1, len(it.preview_text)) for it in long_items) / len(long_items)
        self.assertGreaterEqual(avg_ratio, 6.0)

        # 常に曖昧確率 0.50 を返すモック（Stage 2 ゲート挙動のみ純粋検証）
        ambiguous_client = MockDecisionClient(scorer=lambda s, q: {"probability": 0.50})

        sorter_short = DecisionSorter(
            ambiguous_client, max_api_calls=50, leaf_size=5, num_pivots=3,
            amb_margin=0.15, adaptive_stage2_ratio=3.0, seed=42,
        )
        plan_short = sorter_short.sort(short_items[:5], criterion="test")
        self.assertEqual(plan_short.stage2_escalations, 0)

        sorter_long = DecisionSorter(
            ambiguous_client, max_api_calls=50, leaf_size=5, num_pivots=3,
            amb_margin=0.15, adaptive_stage2_ratio=3.0, seed=42,
        )
        plan_long = sorter_long.sort(long_items[:5], criterion="test")
        self.assertGreater(plan_long.stage2_escalations, 0)

        # ヘッド・テール抽出が末尾の手がかりを保持すること
        tail_clue = "【末尾の重要手がかり】最終承認完了"
        long_doc = "冒頭テキスト。" + ("定型文章。" * 600) + tail_clue
        clipped = DecisionSorter._clip_head_tail(long_doc, 400)
        self.assertIn("冒頭テキスト", clipped)
        self.assertIn(tail_clue, clipped)

    def test_filing_language_unified_and_fair_baselines(self) -> None:
        """Exp F1 の日本語統一データ上で文字 bi-gram TF-IDF が有意に機能し、LLM パス正規化が動くこと。"""
        with tempfile.TemporaryDirectory() as tmpdir:
            root_path, id_items, id_truth, ood_items, _ = build_filing_filesystem_dataset(Path(tmpdir), seed=42)
            # ファイル名に連番なし
            for it in list(id_items) + list(ood_items):
                self.assertIsNone(re.search(r"\d", it.title), f"Digits in title: {it.title}")

            adapter_b = FolderTreeAdapter.from_filesystem(root_path, view_mode="view_b_folder_summary")
            leaf_summaries: Dict[str, str] = {}
            for cat in adapter_b.get_children(str(root_path)):
                for sub in adapter_b.get_children(cat.node_id):
                    leaf_summaries[sub.node_id] = sub.summary

            all_items = list(id_items) + list(ood_items)
            kw_res = _run_keyword_tfidf_baseline(all_items, leaf_summaries, id_truth)
            # 言語統一後は 0% ではなく有意な非 AI ベースライン精度になること
            self.assertGreaterEqual(kw_res["id_accuracy"], 0.45, f"Unexpected low TF-IDF acc: {kw_res}")

            # 柔軟パス正規化パーサの検証
            rel_to_abs = {
                Path(fid).relative_to(root_path).as_posix(): fid
                for fid in leaf_summaries
            }
            target_abs = rel_to_abs["engineering/auth"]
            self.assertEqual(_resolve_folder_prediction("engineering/auth", rel_to_abs), target_abs)
            self.assertEqual(_resolve_folder_prediction("/engineering/auth/", rel_to_abs), target_abs)
            self.assertEqual(_resolve_folder_prediction("company_workspace/engineering/auth", rel_to_abs), target_abs)
            self.assertEqual(_resolve_folder_prediction("ENGINEERING/AUTH", rel_to_abs), target_abs)
            self.assertEqual(_resolve_folder_prediction("auth", rel_to_abs), target_abs)
            self.assertEqual(_resolve_folder_prediction("NONE", rel_to_abs), "")

    def test_exp_a1_unstructured_and_independent_trials(self) -> None:
        """Exp A1 の質問が KV 表記を含まず、試行シードごとに異なる質問集合となること。"""
        q1, t1 = build_independent_elicitation_trial(trial_seed=1000, n_pairs=8)
        q2, t2 = build_independent_elicitation_trial(trial_seed=1017, n_pairs=8)
        self.assertEqual(len(q1), 8)
        self.assertNotEqual(q1, q2)
        for q in q1 + q2:
            self.assertNotIn("date=", q)
            self.assertNotIn("urgency=", q)
            self.assertNotIn("length=", q)
            self.assertNotIn("stage=", q)
        # 4 仮説が互いに弁別可能な真値テーブルであること
        for tbl in (t1, t2):
            sigs = {
                h: tuple(tbl[q][h] for q in tbl)
                for h in ("chronological", "dependency", "urgency", "length")
            }
            self.assertEqual(len(set(sigs.values())), 4)

    def test_exp_r1_no_leaks_and_unsupervised_clustering(self) -> None:
        """Exp R1 のコーパスが 60 クエリ・露骨注記なし・ランダム名で、教師なしクラスタリングが高純度であること。"""
        docs, queries = build_prerag_corpus(seed=42)
        self.assertEqual(len(docs), 70)
        self.assertEqual(len(queries), 60)

        for d in docs:
            self.assertIsNone(re.search(r"\d", d.title), f"Digits leaked in Pre-RAG title: {d.title}")
            self.assertNotIn("上書きして有効", d.text)
            self.assertNotIn("作成当時の過去メモ", d.text)

        valid_docs = [d for d in docs if d.doc_role != "noise"]
        clusters, stats = cluster_docs_unsupervised(valid_docs, sim_threshold=0.28)
        self.assertGreaterEqual(stats["purity"], 0.90, f"Low unsupervised cluster purity: {stats}")
        self.assertGreaterEqual(len(clusters), 18)
        self.assertLessEqual(len(clusters), 24)


if __name__ == "__main__":
    unittest.main()
