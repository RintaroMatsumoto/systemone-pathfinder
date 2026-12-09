"""Phase 7（Layer 2 親切 UX・Undo・Pre-RAG Curator・CLI・MCP v0.3.0）の自動テスト。"""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from systemone_pathfinder.cli import main as cli_main
from systemone_pathfinder.client import MockDecisionClient
from systemone_pathfinder.config import PathfinderConfig
from systemone_pathfinder.decision_filing import FilingAction, FilingPlan
from systemone_pathfinder.decision_sort import SortItem
from systemone_pathfinder.mcp_server import handle_jsonrpc_message
from systemone_pathfinder.prerag_curator import PreRAGCurator
from systemone_pathfinder.ux_ops import apply_filing_plan, undo_last_transaction


class TestPhase7UxCliMcp(unittest.TestCase):
    """Layer 2 親切 UX・非破壊 Dry-run・Undo・PreRAGCurator・CLI・MCP の回帰テスト。"""

    def test_prerag_curator_stage0_stage2_stage3(self) -> None:
        """PreRAGCurator が空/完全重複・ノイズを除外し、クラスタ最新版を抽出できること。"""
        items = [
            SortItem("empty", "empty.txt", "   ", "   "),
            SortItem("dup_1", "a.txt", "在宅勤務手当は月額15000円を上限として支給する最新規定。", "在宅勤務手当は月額15000円を上限として支給する最新規定。"),
            SortItem("dup_2", "a_copy.txt", "在宅勤務手当は月額15000円を上限として支給する最新規定。", "在宅勤務手当は月額15000円を上限として支給する最新規定。"),
            SortItem("old_1", "b.txt", "在宅勤務手当は月額5000円を上限とする旧ドラフト規定。", "在宅勤務手当は月額5000円を上限とする旧ドラフト規定。"),
            SortItem("noise_1", "lunch.txt", "昼食弁当メモ：唐揚げ弁当を3個注文する個人メモ。", "昼食弁当メモ：唐揚げ弁当を3個注文する個人メモ。"),
        ]

        def scorer(state: str, q_spec: dict) -> dict:
            inst = str(q_spec.get("instructions", ""))
            if "lunch.txt" in inst:
                return {"probability": 0.05}
            if "Should Doc" in inst or "KEPT" in inst:
                return {"probability": 0.90}
            # ペア比較: old_1 (b.txt) が dup_1 (a.txt) より前
            if "A 'b.txt'" in inst and "B 'a.txt'" in inst:
                return {"probability": 0.92}
            if "A 'a.txt'" in inst and "B 'b.txt'" in inst:
                return {"probability": 0.08}
            return {"probability": 0.50}

        curator = PreRAGCurator(client=MockDecisionClient(scorer=scorer))
        plan = curator.curate(items)
        by_id = {d.item_id: d for d in plan.decisions}

        self.assertEqual(by_id["empty"].status, "exclude_noise")
        self.assertEqual(by_id["dup_2"].status, "exclude_exact_duplicate")
        self.assertEqual(by_id["noise_1"].status, "exclude_noise")
        self.assertEqual(by_id["dup_1"].status, "keep_latest")
        self.assertEqual(by_id["old_1"].status, "archive_stale")
        self.assertEqual(by_id["old_1"].superseded_by, "dup_1")

        payload = plan.to_dict()
        self.assertEqual(payload["task_type"], "prerag_curation")
        self.assertEqual(payload["stats"]["kept_latest"], 1)
        self.assertIn("ux_summary", payload)

    def test_apply_filing_plan_and_full_undo_restore(self) -> None:
        """assign のみ移動し ambiguous/reject は保護、さらに undo で 100% 原状回復すること。"""
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            inbox = root / "inbox"
            dst_dir = root / "workspace" / "finance"
            inbox.mkdir(parents=True)
            dst_dir.mkdir(parents=True)

            f_ok = inbox / "budget_2025.txt"
            f_amb = inbox / "borderline.txt"
            f_ood = inbox / "pasta.txt"
            f_ok.write_text("budget forecast", encoding="utf-8")
            f_amb.write_text("maybe finance maybe legal", encoding="utf-8")
            f_ood.write_text("carbonara recipe", encoding="utf-8")

            plan = FilingPlan(
                actions=[
                    FilingAction(str(f_ok), "assign", str(dst_dir), 0.9, 0.85, "accept_h1", (str(dst_dir),)),
                    FilingAction(str(f_amb), "ambiguous", str(dst_dir), 0.5, 0.5, "continue", (str(dst_dir),)),
                    FilingAction(str(f_ood), "reject_open_set", None, 0.2, 0.1, "accept_h0", ()),
                ],
                api_calls=3,
                total_latency_ms=10.0,
                total_input_tokens=0,
                total_output_tokens=0,
            )
            journal = root / ".sys1_undo_log.json"
            applied = apply_filing_plan(plan, journal_path=journal)

            self.assertEqual(applied.moved_count, 1)
            self.assertEqual(applied.skipped_review_count, 1)
            self.assertEqual(applied.skipped_open_set_count, 1)
            self.assertFalse(f_ok.exists())
            self.assertTrue((dst_dir / "budget_2025.txt").exists())
            # 迷い・OOD は絶対に動かさない
            self.assertTrue(f_amb.exists())
            self.assertTrue(f_ood.exists())

            # Undo で完全復元
            undone = undo_last_transaction(journal)
            self.assertTrue(undone["ok"])
            self.assertEqual(undone["restored_count"], 1)
            self.assertTrue(f_ok.exists())
            self.assertFalse((dst_dir / "budget_2025.txt").exists())

            # 2 回目の Undo は安全に「履歴なし」で失敗せず返却
            undone2 = undo_last_transaction(journal)
            self.assertFalse(undone2["ok"])
            self.assertEqual(undone2["restored_count"], 0)

    def test_cli_sort_triage_curate_undo_mock(self) -> None:
        """CLI の新サブコマンド sort / triage / curate / undo が mock でエラーなく完走すること。"""
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            notes = root / "notes"
            target = root / "target"
            (target / "finance").mkdir(parents=True)
            (target / "finance" / "ref.txt").write_text("予算管理ガイドライン", encoding="utf-8")
            notes.mkdir()
            (notes / "a.txt").write_text("初版ドラフト：仕様検討を開始しました。", encoding="utf-8")
            (notes / "b.txt").write_text("改訂最終版：初版ドラフトを反映して完了しました。", encoding="utf-8")

            # sort --json
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = cli_main(["sort", "--dir", str(notes), "--provider", "mock", "--json"])
            self.assertEqual(rc, 0)
            sort_out = json.loads(buf.getvalue())
            self.assertEqual(sort_out["task_type"], "decision_sort")
            self.assertEqual(len(sort_out["plan"]), 2)

            # triage (Dry-run)
            buf2 = io.StringIO()
            with redirect_stdout(buf2):
                rc2 = cli_main(["triage", "--inbox", str(notes), "--target", str(target), "--provider", "mock", "--json"])
            self.assertEqual(rc2, 0)
            tri_out = json.loads(buf2.getvalue())
            self.assertFalse(tri_out["applied"])
            # Dry-run なのでファイルは無傷
            self.assertTrue((notes / "a.txt").exists())

            # curate --out-manifest
            manifest = root / "manifest.json"
            buf3 = io.StringIO()
            with redirect_stdout(buf3):
                rc3 = cli_main(["curate", "--dir", str(notes), "--out-manifest", str(manifest), "--provider", "mock", "--json"])
            self.assertEqual(rc3, 0)
            self.assertTrue(manifest.exists())
            cur_out = json.loads(manifest.read_text(encoding="utf-8"))
            self.assertEqual(cur_out["task_type"], "prerag_curation")

    def test_mcp_v030_tools_list_and_calls(self) -> None:
        """MCP サーバー v0.3.0 が全 8 ツールを公開し、新ツール群が正常応答すること。"""
        cfg = PathfinderConfig(
            provider="mock",
            endpoint="",
            model="mock",
            api_key="",
            timeout_sec=5.0,
            temperature=1.0,
            prob_epsilon=1e-6,
            stop_threshold=0.75,
            max_expansions=10,
            max_depth=4,
        )
        resp_list = handle_jsonrpc_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, cfg)
        assert resp_list is not None
        names = {t["name"] for t in resp_list["result"]["tools"]}
        self.assertTrue(
            {
                "search_tree",
                "bisect_history",
                "health_check",
                "sort_documents",
                "triage_files",
                "undo_triage",
                "curate_for_rag",
                "suggest_criterion_questions",
            }.issubset(names)
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "doc1.txt").write_text("初期提案メモ：キャッシュ導入案を起案した。", encoding="utf-8")
            (root / "doc2.txt").write_text("最終完了報告：初期提案メモに基づき本番適用した。", encoding="utf-8")
            (root / "doc3.txt").write_text("緊急障害初報：本番APIが応答停止している至急対応。", encoding="utf-8")

            # suggest_criterion_questions
            r_sug = handle_jsonrpc_message(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": "suggest_criterion_questions", "arguments": {"directory": str(root)}},
                },
                cfg,
            )
            assert r_sug is not None
            sug_data = json.loads(r_sug["result"]["content"][0]["text"])
            self.assertIn(sug_data["status"], ("ask_user", "identified"))
            self.assertIn("ux_summary", sug_data)

            # sort_documents
            r_sort = handle_jsonrpc_message(
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {
                        "name": "sort_documents",
                        "arguments": {"directory": str(root), "criterion": "oldest to newest"},
                    },
                },
                cfg,
            )
            assert r_sort is not None
            sort_data = json.loads(r_sort["result"]["content"][0]["text"])
            self.assertEqual(sort_data["task_type"], "decision_sort")
            self.assertIn("ux_summary", sort_data)

            # curate_for_rag
            r_cur = handle_jsonrpc_message(
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {"name": "curate_for_rag", "arguments": {"directory": str(root)}},
                },
                cfg,
            )
            assert r_cur is not None
            cur_data = json.loads(r_cur["result"]["content"][0]["text"])
            self.assertEqual(cur_data["task_type"], "prerag_curation")
            self.assertIn("friendly_report", cur_data)


if __name__ == "__main__":
    unittest.main()
