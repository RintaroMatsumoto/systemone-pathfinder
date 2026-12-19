# -*- coding: utf-8 -*-
"""v0.8.0 UX・MCP・CLI・Skills 全面統一のユニット＆結合テスト（オフライン・コスト $0）。"""

from __future__ import annotations

import contextlib
import io
import json
import os
import struct
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import systemone_gate  # noqa: E402
import systemone_memory  # noqa: E402
import systemone_pathfinder  # noqa: E402
from systemone_gate.bundle import BundleValidationError  # noqa: E402
from systemone_gate.cli import main as gate_cli_main  # noqa: E402
from systemone_gate.mcp_server import execute_tool as execute_gate_tool  # noqa: E402
from systemone_gate.ops import (  # noqa: E402
    GateOpsError,
    build_request_from_dict,
    calibrate_bundle,
    evaluate_adhoc_criteria,
    init_bundle,
    load_bundle,
    teach,
    undo,
)
from systemone_memory.cli import main as memory_cli_main  # noqa: E402
from systemone_memory.mcp_server import execute_tool as execute_memory_tool  # noqa: E402
from systemone_memory.store import FileMemoryStore  # noqa: E402
from systemone_pathfinder.cli import main as find_cli_main  # noqa: E402
from systemone_pathfinder.config import PathfinderConfig  # noqa: E402
from systemone_pathfinder.mcp_server import (  # noqa: E402
    DEFAULT_TEXT_TAU_ACCEPT,
    DEFAULT_TEXT_TAU_REJECT,
    DEFAULT_VISUAL_TAU_ACCEPT,
    DEFAULT_VISUAL_TAU_REJECT,
    execute_tool as execute_core_tool,
)
from systemone_pathfinder.unified_mcp import (  # noqa: E402
    execute_unified_tool,
    get_unified_tools_schema,
    parse_profiles,
)


def _make_png_bytes(width: int = 640, height: int = 640) -> bytes:
    """外部依存ゼロで最小の有効 PNG バイト列を生成する。"""
    sig = b"\x89PNG\r\n\x1a\n"

    def _chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    raw_scanline = b"\x00" + b"\xff\x00\x00" * width
    # IDAT は軽量化のため 1 行分相当でもヘッダ読取には十分だが、実サイズ整合のため全行を圧縮
    compressed = zlib.compress(raw_scanline * height, level=1)
    return sig + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", compressed) + _chunk(b"IEND", b"")


def _mock_cfg(provider: str = "mock", model: str = "mock", endpoint: str = "") -> PathfinderConfig:
    return PathfinderConfig(
        provider=provider,  # type: ignore[arg-type]
        endpoint=endpoint,
        model=model,
        api_key="",
        timeout_sec=30.0,
        temperature=1.0,
        prob_epsilon=1e-6,
        stop_threshold=0.75,
        max_expansions=30,
        max_depth=5,
    )


class TestGatekeeperOnboardingAndClosedLoop(unittest.TestCase):
    """Gatekeeper: init_bundle / ad-hoc L0 criteria / attachment auto-infer / calibrate & undo。"""

    def test_init_bundle_dry_run_apply_undo_and_guardrails(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out_path = Path(td) / "expense_bundle.json"
            dry = init_bundle(
                bundle_id="expense_v1",
                criteria=["領収書に日付と金額が明記されている", "合計が5万円以内である"],
                prohibitions=["社外秘", "テストデータ"],
                defer_keywords=["特例"],
                evidence_notes=["経費精算規程 v3.2"],
                out_path=out_path,
                apply=False,
            )
            self.assertTrue(dry["dry_run"])
            self.assertFalse(dry["written"])
            self.assertFalse(out_path.exists())
            self.assertEqual(dry["questions_count"], 3)  # 2 criteria + is_review_document
            self.assertEqual(dry["rules_count"], 2)
            self.assertIn("プレビュー", dry["ux_summary"])

            # 未校正 L2 直接指定は拒否
            with self.assertRaises(GateOpsError):
                init_bundle(bundle_id="bad_l2", criteria=["check 1"], maturity_level="L2_LIMITED_AUTO")

            # apply=True で保存し、署名検証と undo を確認
            saved = init_bundle(
                bundle_id="expense_v1",
                criteria=["領収書に日付と金額が明記されている", "合計が5万円以内である"],
                prohibitions=["社外秘"],
                out_path=out_path,
                apply=True,
            )
            self.assertFalse(saved["dry_run"])
            self.assertTrue(saved["written"])
            self.assertTrue(out_path.is_file())
            loaded = load_bundle(out_path)
            self.assertEqual(loaded.bundle_hash, saved["bundle_hash"])
            self.assertEqual(loaded.maturity["level"], "L1")

            undone = undo(Path(td))
            self.assertEqual(undone["restored"], 1)
            self.assertEqual(undone["op"], "bundle_write_undo")
            self.assertFalse(out_path.exists())

    def test_adhoc_l0_criteria_evaluation_live_mock_and_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            img = Path(td) / "receipt.png"
            img.write_bytes(_make_png_bytes(640, 640))
            req = build_request_from_dict(
                {
                    "case_id": "adhoc_01",
                    "text": "出張精算 12,000円（2026-12-01）",
                    "attachments": [str(img)],
                }
            )
            self.assertEqual(len(req.parts), 1)
            self.assertEqual(req.parts[0].kind, "image")
            self.assertEqual(req.parts[0].mime_type, "image/png")
            self.assertEqual(req.metadata.get("image_long_edge_px"), 640)

            res = evaluate_adhoc_criteria(
                ["領収書に日付と金額が明記されている", "5万円以内である"],
                req,
                live=True,
                cfg=_mock_cfg(),
            )
            self.assertEqual(res["action"], "DEFER")  # L0 は必ず安全側 DEFER
            self.assertTrue(res["adhoc_l0"])
            self.assertEqual(len(res["criterion_results"]), 2)
            self.assertIn("お試しチェック結果", res["ux_badge"])
            self.assertIn("L0", res["ux_summary"])

    def test_attachment_auto_inference_and_backward_compat(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p_jpg = Path(td) / "photo.jpg"
            p_pdf = Path(td) / "doc.pdf"
            p_wav = Path(td) / "voice.wav"
            p_mp4 = Path(td) / "clip.mp4"
            p_jpg.write_bytes(b"\xff\xd8\xff\xd9")
            p_pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
            p_wav.write_bytes(b"RIFF\x00\x00\x00\x00WAVE")
            p_mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42")

            req = build_request_from_dict(
                {
                    "case_id": "att_test",
                    "attachments": [
                        str(p_jpg),
                        {"path": str(p_pdf)},
                        {"kind": "audio", "path": str(p_wav)},
                        str(p_mp4),
                    ],
                }
            )
            self.assertEqual([p.kind for p in req.parts], ["image", "pdf", "audio", "video"])
            self.assertEqual(req.parts[0].mime_type, "image/jpeg")
            self.assertEqual(req.parts[2].mime_type, "audio/wav")
            self.assertEqual(req.parts[3].mime_type, "video/mp4")

    def test_calibrate_bundle_fail_closed_then_promote_l2_with_teach_sync_and_undo(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            b_path = td_p / "bundle.json"
            store_dir = td_p / "store"
            init_bundle(
                bundle_id="cal_test",
                criteria=["金額が妥当である"],
                include_ood_check=False,
                out_path=b_path,
                apply=True,
            )
            teach(
                store_dir,
                text="1万円超は上長押印必須",
                rationale="監査指摘対象のため",
                source="lead-1",
                apply=True,
            )

            # 1) サンプル不足 (10 < 19) -> fail-closed で昇格拒否
            too_few = [{"score": 0.05, "unsafe": False} for _ in range(10)]
            res_few = calibrate_bundle(b_path, samples=too_few, promote_to_l2=True, apply=True)
            self.assertFalse(res_few["calibrated"])
            self.assertFalse(res_few["applied"])
            self.assertEqual(res_few["samples_needed"], 9)
            self.assertEqual(res_few["maturity_after"], "L1")

            # 2) 20 件 (18 safe + 2 unsafe) で校正 + 赤入れ同期 + L2 昇格（JSONL 形式も確認）
            jsonl_path = td_p / "labeled_shadow.jsonl"
            lines = []
            for i in range(18):
                lines.append(
                    json.dumps(
                        {"certificate": {"scores": {"risk_score": 0.02 + i * 0.005}}, "label": "APPROVE"},
                        ensure_ascii=False,
                    )
                )
            lines.append(json.dumps({"score": 0.72, "label": "REJECT"}))
            lines.append(json.dumps({"score": 0.85, "unsafe": True}))
            lines.append(json.dumps({"score": 0.10}))  # 未ラベル行はスキップされる
            jsonl_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

            preview = calibrate_bundle(
                b_path, samples_path=jsonl_path, store_dir=store_dir, promote_to_l2=True, apply=False
            )
            self.assertTrue(preview["dry_run"])
            self.assertTrue(preview["calibrated"])
            self.assertEqual(preview["n_samples"], 20)
            self.assertEqual(preview["skipped_unlabeled"], 1)
            self.assertEqual(len(preview["synced_teach_entries"]), 1)
            self.assertEqual(preview["maturity_after"], "L2")
            self.assertEqual(load_bundle(b_path).maturity["level"], "L1")  # dry-run で未変更

            applied = calibrate_bundle(
                b_path, samples_path=jsonl_path, store_dir=store_dir, promote_to_l2=True, apply=True
            )
            self.assertTrue(applied["applied"])
            updated_bundle = load_bundle(b_path)
            self.assertEqual(updated_bundle.maturity["level"], "L2")
            self.assertEqual(updated_bundle.conformal["n_calibration"], 20)
            self.assertLess(float(updated_bundle.conformal["thresholds"]["0.05"]), 0.72)

            # L2 昇格後に gate_evaluate で低リスク案件が APPROVE になることを確認
            ev = execute_gate_tool(
                "gate_evaluate",
                {
                    "bundle_path": str(b_path),
                    "request": {"case_id": "ok_1", "text": "正常申請", "evidence_ids": ["policy_default"]},
                    "answers": {"q_01": {"probability": 0.99}},
                },
            )
            self.assertEqual(ev["action"], "APPROVE")

            # gate_undo で L1 へ完全巻き戻し
            und = undo(td_p)
            self.assertEqual(und["restored"], 1)
            self.assertEqual(load_bundle(b_path).maturity["level"], "L1")

    def test_gate_cli_init_evaluate_criteria_and_calibrate(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            b_path = td_p / "cli_bundle.json"
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = gate_cli_main(
                    [
                        "init",
                        "--id",
                        "cli_v1",
                        "--criteria",
                        "日付がある",
                        "--out",
                        str(b_path),
                        "--apply",
                        "--json",
                    ]
                )
            self.assertEqual(rc, 0)
            self.assertTrue(b_path.is_file())

            buf2 = io.StringIO()
            with mock.patch.dict(os.environ, {"DECIDER_PROVIDER": "mock", "DECIDER_MODEL": "mock"}):
                with contextlib.redirect_stdout(buf2):
                    rc2 = gate_cli_main(
                        [
                            "evaluate",
                            "--criteria",
                            "日付がある",
                            "--text",
                            "精算申請 2026-12-01",
                            "--live",
                            "--json",
                        ]
                    )
            self.assertEqual(rc2, 0)
            eval_out = json.loads(buf2.getvalue())
            self.assertTrue(eval_out["adhoc_l0"])
            self.assertEqual(eval_out["action"], "DEFER")


class TestCriticalBugFixesAndParity(unittest.TestCase):
    """Paper 5 v1.1 視覚デフォルト・統合 MCP cfg 伝播・curate_memory 安全弁・CLI パリティ。"""

    def test_triage_files_auto_selects_visual_vs_text_thresholds(self) -> None:
        cfg = _mock_cfg()
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            target = td_p / "workspace"
            (target / "finance").mkdir(parents=True)
            (target / "finance" / "guide.md").write_text("Finance receipts and invoices", encoding="utf-8")

            # テキストのみ -> 0.60 / 0.40
            inbox_txt = td_p / "inbox_txt"
            inbox_txt.mkdir()
            (inbox_txt / "note.md").write_text("Invoice memo", encoding="utf-8")
            res_txt = execute_core_tool(
                "triage_files",
                {"inbox_dir": str(inbox_txt), "target_root": str(target), "include_media": "false"},
                cfg,
            )
            self.assertEqual(res_txt["effective_thresholds"]["mode"], "text_default")
            self.assertEqual(res_txt["effective_thresholds"]["tau_accept"], DEFAULT_TEXT_TAU_ACCEPT)
            self.assertEqual(res_txt["effective_thresholds"]["tau_reject"], DEFAULT_TEXT_TAU_REJECT)

            # 視覚ファイルあり -> Paper 5 v1.1 校正済み 0.95 / 0.05
            inbox_vis = td_p / "inbox_vis"
            inbox_vis.mkdir()
            (inbox_vis / "receipt.png").write_bytes(_make_png_bytes(640, 640))
            res_vis = execute_core_tool(
                "triage_files",
                {"inbox_dir": str(inbox_vis), "target_root": str(target), "include_media": "auto"},
                cfg,
            )
            self.assertEqual(res_vis["effective_thresholds"]["mode"], "visual_calibrated")
            self.assertEqual(res_vis["effective_thresholds"]["tau_accept"], DEFAULT_VISUAL_TAU_ACCEPT)
            self.assertEqual(res_vis["effective_thresholds"]["tau_reject"], DEFAULT_VISUAL_TAU_REJECT)

    def test_search_tree_enables_sprt_leaf_only_automatically_for_visual(self) -> None:
        cfg = _mock_cfg()
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            (td_p / "diagram.png").write_bytes(_make_png_bytes(640, 640))
            res_vis = execute_core_tool(
                "search_tree",
                {"query": "diagram", "root": str(td_p), "use_sprt": True, "include_media": "auto"},
                cfg,
            )
            self.assertTrue(res_vis["sprt_leaf_only"])
            self.assertIn("ux_summary", res_vis)

            res_txt = execute_core_tool(
                "search_tree",
                {"query": "diagram", "root": str(td_p), "use_sprt": True, "include_media": "false"},
                cfg,
            )
            self.assertFalse(res_txt["sprt_leaf_only"])

    def test_unified_mcp_propagates_cfg_to_memory_and_gate(self) -> None:
        # 環境変数に壊れたエンドポイントがあっても、明示 cfg(mock) が memory / gate へ貫通する
        bad_env = {
            "DECIDER_PROVIDER": "systemone",
            "DECIDER_ENDPOINT": "http://127.0.0.1:19999",
            "DECIDER_MODEL": "nonexistent-model",
        }
        mock_cfg = _mock_cfg(provider="mock", model="mock")
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ, bad_env):
            td_p = Path(td)
            (td_p / "m1.md").write_text("規程メモ 第1版: 上限 1000円", encoding="utf-8")
            mem_res = execute_unified_tool(
                "curate_memory",
                {"directory": str(td_p), "temporal_mode": "metadata_only"},
                mock_cfg,
            )
            self.assertIn("ux_summary", mem_res)
            self.assertTrue(mem_res["dry_run"])

            gate_res = execute_unified_tool(
                "gate_evaluate",
                {
                    "criteria": ["金額が明記されている"],
                    "request": {"case_id": "cfg_prop", "text": "金額 1000円"},
                    "live": True,
                },
                mock_cfg,
            )
            self.assertEqual(gate_res["execution_mode"], "live")
            self.assertEqual(gate_res["decider_capabilities"]["provider"], "mock")

    def test_curate_memory_dry_run_safety_in_mcp_and_cli(self) -> None:
        cfg = _mock_cfg()
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            src_dir = td_p / "mem_src"
            store_dir = td_p / "mem_store"
            src_dir.mkdir()
            (src_dir / "note1.md").write_text("設計決定: タイムアウトは 30 秒にする。", encoding="utf-8")

            # MCP: store_dir を渡しても既定 dry_run=True なのでストアを作成/変更しない
            dry = execute_memory_tool(
                "curate_memory",
                {"directory": str(src_dir), "store_dir": str(store_dir)},
                cfg=cfg,
            )
            self.assertTrue(dry["dry_run"])
            self.assertNotIn("applied", dry)
            self.assertFalse((store_dir / "manifest.json").exists())

            # MCP: dry_run=False で適用される
            applied = execute_memory_tool(
                "curate_memory",
                {"directory": str(src_dir), "store_dir": str(store_dir), "dry_run": False},
                cfg=cfg,
            )
            self.assertFalse(applied["dry_run"])
            self.assertIn("applied", applied)
            self.assertTrue((store_dir / "manifest.json").exists())

            # CLI: --store のみ（--apply なし）はプレビューのみ
            store_cli = td_p / "mem_store_cli"
            buf = io.StringIO()
            with mock.patch.dict(os.environ, {"DECIDER_PROVIDER": "mock", "DECIDER_MODEL": "mock"}):
                with contextlib.redirect_stdout(buf):
                    rc = memory_cli_main(["curate", "--dir", str(src_dir), "--store", str(store_cli), "--json"])
            self.assertEqual(rc, 0)
            cli_out = json.loads(buf.getvalue())
            self.assertTrue(cli_out["dry_run"])
            self.assertFalse((store_cli / "manifest.json").exists())

    def test_find_cli_new_v080_flags(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            (td_p / "a.md").write_text("## v1\nold\n\n## v2\nnew change\n", encoding="utf-8")
            (td_p / "img.png").write_bytes(_make_png_bytes(640, 640))

            buf_tree = io.StringIO()
            with contextlib.redirect_stdout(buf_tree):
                rc1 = find_cli_main(
                    [
                        "tree",
                        "--root",
                        str(td_p),
                        "--query",
                        "new change",
                        "--include-media",
                        "auto",
                        "--sprt",
                        "--provider",
                        "mock",
                        "--json",
                    ]
                )
            self.assertEqual(rc1, 0)
            t_out = json.loads(buf_tree.getvalue())
            self.assertTrue(t_out["sprt_leaf_only"])
            self.assertTrue(t_out["media_loaded"])

            buf_bi = io.StringIO()
            with contextlib.redirect_stdout(buf_bi):
                rc2 = find_cli_main(
                    [
                        "bisect",
                        "--file",
                        str(td_p / "a.md"),
                        "--query",
                        "new change",
                        "--mode",
                        "transition",
                        "--reprobe-votes",
                        "3",
                        "--symmetric-confirm",
                        "--provider",
                        "mock",
                        "--json",
                    ]
                )
            self.assertEqual(rc2, 0)
            b_out = json.loads(buf_bi.getvalue())
            self.assertEqual(b_out["reprobe_votes"], 3)
            self.assertTrue(b_out["symmetric_confirm"])


class TestAll20McpToolsContractAndVersions(unittest.TestCase):
    """全 20 統合 MCP ツールの TDQS 6 次元・annotations・ux_summary・版数統一を検証。"""

    def test_all_20_tools_have_tdqs_and_annotations(self) -> None:
        tools = get_unified_tools_schema(parse_profiles("all"))
        self.assertEqual(len(tools), 21)
        for tool in tools:
            name = tool["name"]
            self.assertIn("annotations", tool, f"{name} missing annotations")
            for hint in ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint"):
                self.assertIn(hint, tool["annotations"], f"{name} missing annotation {hint}")
            desc_l = tool["description"].lower()
            for kw in ("purpose:", "inputs:", "outputs:", "constraints:", "errors:", "example:"):
                self.assertIn(kw, desc_l, f"{name} description missing TDQS section {kw}")

    def test_ux_summary_present_on_all_domain_tools(self) -> None:
        cfg = _mock_cfg()
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            (td_p / "doc1.md").write_text("公式ガイドライン 第2版: リトライ回数は 3 回。", encoding="utf-8")
            (td_p / "doc2.md").write_text("公式ガイドライン 第1版: リトライ回数は 1 回。", encoding="utf-8")

            cur = execute_unified_tool("curate_for_rag", {"directory": str(td_p)}, cfg)
            self.assertIn("ux_summary", cur)
            self.assertIn("friendly_report", cur)

            hc = execute_unified_tool("health_check", {}, cfg)
            self.assertIn("ux_summary", hc)

            store = FileMemoryStore(td_p / "store")
            from systemone_memory.store import MemoryEntry

            store.put(MemoryEntry(id="e1", text="hello"))
            pur = execute_unified_tool(
                "purge_memory", {"store_dir": str(td_p / "store"), "entry_id": "e1", "dry_run": True}, cfg
            )
            self.assertIn("ux_summary", pur)

            b_path = td_p / "b.json"
            init_out = execute_unified_tool(
                "gate_init_bundle",
                {"bundle_id": "b1", "criteria": ["OK"], "out_path": str(b_path), "dry_run": False},
                cfg,
            )
            self.assertIn("ux_summary", init_out)
            rep = execute_unified_tool("gate_trust_report", {"bundle_path": str(b_path)}, cfg)
            self.assertIn("ux_summary", rep)

    def test_all_packages_version_080_and_articles_fixed(self) -> None:
        self.assertEqual(systemone_pathfinder.__version__, "0.10.0")
        self.assertEqual(systemone_memory.__version__, "0.10.0")
        self.assertEqual(systemone_gate.__version__, "0.10.0")
        for rel in (
            "articles/multimodal-sleep-memory-computer-use.md",
            "articles-en/multimodal-sleep-memory-computer-use-en.md",
        ):
            txt = (ROOT / rel).read_text(encoding="utf-8")
            self.assertNotIn("sys1-memory purge --store ./memory_store --id ", txt, rel)
            self.assertIn("sys1-memory purge --store ./memory_store --entry-id ", txt, rel)


if __name__ == "__main__":
    unittest.main()
