# -*- coding: utf-8 -*-
"""Paper 5 Stage 2 テスト: v0.6.0 マルチモーダル本体拡張と Exp V0 合成証明。"""

from __future__ import annotations

import json
import struct
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from typing import Any, Dict

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "experiments"))

from exp_p5_v0_synthetic import SEED, render_report, run_v0  # noqa: E402
from systemone_pathfinder.capabilities import build_capability_report, infer_model_capabilities  # noqa: E402
from systemone_pathfinder.client import ContentPart, MockDecisionClient, SystemOneResponse  # noqa: E402
from systemone_pathfinder.config import PathfinderConfig  # noqa: E402
from systemone_pathfinder.decision_filing import DecisionFiler, FolderTreeAdapter, FolderView  # noqa: E402
from systemone_pathfinder.decision_sort import SortItem  # noqa: E402
from systemone_pathfinder.mcp_server import execute_tool  # noqa: E402
from systemone_pathfinder.prerag_curator import PreRAGCurator, cluster_items_with_media  # noqa: E402
from systemone_pathfinder.tree_search import FileSystemTreeAdapter, Pathfinder, image_long_edge_px  # noqa: E402
from systemone_pathfinder.ux_ops import load_directory_items, load_directory_items_report  # noqa: E402


def _make_png(path: Path, width: int, height: int, color: int = 200) -> bytes:
    """stdlib のみで単色 RGB PNG を生成する。"""
    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    sig = b"\x89PNG\r\n\x1a\n"
    ihdr = chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
    row = b"\x00" + bytes([color % 256, (color // 2) % 256, 80]) * width
    raw = row * height
    idat = chunk(b"IDAT", zlib.compress(raw, 1))
    iend = chunk(b"IEND", b"")
    data = sig + ihdr + idat + iend
    path.write_bytes(data)
    return data


class _RecordingClient(MockDecisionClient):
    """受け取った state の形式を記録するモッククライアント。"""

    def __init__(self, prob: float = 0.9) -> None:
        super().__init__()
        self.states: list[Any] = []
        self._prob = prob

    def decide(self, state: Any, questions: Dict[str, Any]) -> SystemOneResponse:
        self.states.append(state)
        self.call_count += 1
        answers: Dict[str, Any] = {}
        for qid, spec in questions.items():
            if spec.get("type") == "choice":
                criteria = list((spec.get("criteria") or {}).keys())
                p = 1.0 / max(1, len(criteria))
                answers[qid] = {
                    "choice": criteria[0] if criteria else "",
                    "probabilities": {c: p for c in criteria},
                    "confidence": p,
                }
            else:
                answers[qid] = {"noul": self._prob, "probability": self._prob, "confidence": self._prob}
        return SystemOneResponse(answers=answers, latency_ms=1.0, input_tokens=1300, output_tokens=0)


def _cfg_mock() -> PathfinderConfig:
    return PathfinderConfig(
        provider="mock", endpoint="", model="mock", api_key="", timeout_sec=10.0,
        temperature=1.0, prob_epsilon=1e-6, stop_threshold=0.5, max_expansions=10, max_depth=3,
    )


class TestVisualCore(unittest.TestCase):
    """v0.6.0 コアの視覚探索・ローダー・capabilities を検証する。"""

    def test_png_long_edge_parser(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "a.png"
            data = _make_png(p, 640, 480)
            self.assertEqual(image_long_edge_px(data), 640)

    def test_loader_include_media_modes_and_lowres_guard(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "note.txt").write_text("hello clean text document", encoding="utf-8")
            _make_png(root / "ok.png", 800, 600)
            _make_png(root / "tiny.png", 256, 256)
            (root / "doc.pdf").write_bytes(b"%PDF-1.4 fake")
            mm = infer_model_capabilities("systemone", "gemini-decision-2", "https://example.invalid")
            text_only = infer_model_capabilities("systemone", "strands-decider-e2b", "http://127.0.0.1:8001")

            items_off, rep_off = load_directory_items_report(root, include_media="false", capabilities=mm)
            self.assertEqual(len(items_off), 1)
            self.assertEqual(rep_off["skipped_media"].get(".png"), 2)
            self.assertFalse(rep_off["media_loaded"])

            items_auto, rep_auto = load_directory_items_report(root, include_media="auto", capabilities=mm)
            self.assertEqual(len(items_auto), 3)  # text + ok.png + pdf; tiny.png excluded
            self.assertEqual(rep_auto["loaded_media_count"], 2)
            self.assertEqual(len(rep_auto["skipped_low_resolution"]), 1)
            self.assertTrue(all(it.content_parts for it in items_auto if it.title.endswith((".png", ".pdf"))))

            items_to, rep_to = load_directory_items_report(root, include_media="auto", capabilities=text_only)
            self.assertEqual(len(items_to), 1)
            self.assertEqual(rep_to["skipped_media"].get(".png"), 2)
            self.assertFalse(rep_to["media_loaded"])

            # 後方互換: include_media なしはテキストのみ
            self.assertEqual(len(load_directory_items(root)), 1)

    def test_filesystem_tree_adapter_visual_leaf(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sub = root / "topic"
            sub.mkdir()
            (sub / "note.md").write_text("text only document", encoding="utf-8")
            _make_png(sub / "chart.png", 700, 700)
            _make_png(sub / "small.png", 200, 200)
            adapter = FileSystemTreeAdapter(root, include_media=True)
            children = adapter.get_children(str(sub))
            names = [c.label for c in children]
            self.assertIn("note.md", names)
            self.assertIn("chart.png", names)
            self.assertNotIn("small.png", names)
            self.assertEqual(adapter.skipped_low_res, ["small.png"])
            parts = adapter.leaf_content_parts(str(sub / "chart.png"))
            self.assertEqual(len(parts), 1)
            self.assertEqual(parts[0].kind, "image")
            client = _RecordingClient(prob=0.9)
            finder = Pathfinder(client=client, adapter=adapter, stop_threshold=0.5, max_expansions=5, max_depth=3)
            res = finder.search("which chart shows the peak?", root_id=str(root), top_k=1)
            self.assertGreaterEqual(res.api_calls, 1)
            saw_media = any(
                isinstance(st, (list, tuple)) and any(isinstance(p, ContentPart) and p.kind == "image" for p in st)
                for st in client.states
            )
            self.assertTrue(saw_media)

    def test_mcp_include_media_fields_and_doctor_report(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "a.txt").write_text("alpha document content", encoding="utf-8")
            _make_png(root / "b.png", 640, 480)
            cfg = _cfg_mock()
            out = execute_tool("sort_documents", {"directory": str(root), "criterion": "order", "include_media": "auto"}, cfg)
            self.assertIn("media_report", out)
            self.assertTrue(out["media_report"]["media_loaded"])
            self.assertEqual(out["skipped_media"], {})
            out_off = execute_tool("sort_documents", {"directory": str(root), "criterion": "order"}, cfg)
            self.assertEqual(out_off["media_report"]["include_media_requested"], "false")
            search = execute_tool("search_tree", {"query": "alpha", "root": str(root), "include_media": "auto"}, cfg)
            self.assertTrue(search["media_loaded"])
            report = build_capability_report(cfg)
            self.assertEqual(report["visual_search"]["version"], "0.10.1")
            self.assertTrue(report["visual_search"]["decider_native_vision"])
            text_cfg = PathfinderConfig(
                provider="systemone", endpoint="http://127.0.0.1:8001", model="strands-decider-e2b", api_key="",
                timeout_sec=10.0, temperature=1.0, prob_epsilon=1e-6, stop_threshold=0.75, max_expansions=10, max_depth=3,
            )
            report2 = build_capability_report(text_cfg, caller_modalities=("text",))
            self.assertFalse(report2["visual_search"]["decider_native_vision"])
            self.assertEqual(report2["visual_search"]["tools"]["search_tree"], "text_only_fallback")


class TestVisualFilingAndPrerag(unittest.TestCase):
    """視覚 Open-Set 仕訳・視覚 Pre-RAG の ContentPart 伝播とクラスタリング。"""

    def test_decision_filer_passes_media_and_rejects_ood(self) -> None:
        folders = {
            "invoices": FolderView("invoices", "Invoices", ("inv1.png",), ("Invoice total",), "view_b_folder_summary"),
            "receipts": FolderView("receipts", "Receipts", ("rec1.png",), ("Receipt total",), "view_b_folder_summary"),
        }
        adapter = FolderTreeAdapter(
            virtual_folders=folders,
            virtual_children={"root": ["invoices", "receipts"]},
            leaf_ids={"invoices", "receipts"},
        )
        # 仮想ルートを追加
        adapter._virtual_folders["root"] = FolderView("root", "Root", (), (), "view_b_folder_summary")  # type: ignore[attr-defined]
        adapter._virtual_children["root"] = ["invoices", "receipts"]  # type: ignore[attr-defined]
        client = _RecordingClient(prob=0.1)  # 低帰属確率 → reject_open_set
        item = SortItem(
            item_id="x.png", title="x.png", preview_text="[visual]", full_text="[visual]",
            content_parts=(ContentPart.image(b"\x89PNG\r\n\x1a\n" + b"0" * 32, filename="x.png"),),
        )
        filer = DecisionFiler(client=client, adapter=adapter, top_m=2, tau_accept=0.65, tau_reject=0.40, max_api_calls=20)
        plan = filer.file_items([item], root_id="root", criterion="file by document type")
        self.assertEqual(plan.actions[0].decision, "reject_open_set")
        saw_media = any(
            isinstance(st, (list, tuple)) and any(isinstance(p, ContentPart) and p.kind == "image" for p in st)
            for st in client.states
        )
        self.assertTrue(saw_media)

    def test_prerag_visual_cluster_dedupe_and_latest(self) -> None:
        img_old = ContentPart.image(b"\x89PNG\r\n\x1a\n" + b"old", filename="q3_v1.png")
        img_new = ContentPart.image(b"\x89PNG\r\n\x1a\n" + b"new", filename="q3_v2.png")
        items = [
            SortItem("old", "q3_v1.png", "[visual media]", "[visual media]", {"visual_group": "q3"}, (img_old,)),
            SortItem("new", "q3_v2.png", "[visual media]", "[visual media]", {"visual_group": "q3"}, (img_new,)),
            SortItem("dup_old", "q3_copy.png", "[visual media]", "[visual media]", {"visual_group": "q3"}, (img_old,)),
        ]
        groups = cluster_items_with_media(items)
        self.assertEqual(len(groups), 1)
        self.assertEqual(len(groups[0]), 3)
        # 版番号の新しい方を最新として選ぶスコアラー（決定論的モック）
        def scorer(state: str, q_spec: Dict[str, Any]) -> Dict[str, Any]:
            instr = str(q_spec.get("instructions", ""))
            if "AFTER" in instr or "EARLIER" in instr:
                return {"noul": 0.8, "probability": 0.8}
            return {"noul": 0.9, "probability": 0.9}
        client = _RecordingClient(prob=0.9)
        curator = PreRAGCurator(client=client, keep_threshold=0.5, max_api_calls=50, seed=42)
        plan = curator.curate(items)
        statuses = {d.item_id: d.status for d in plan.decisions}
        self.assertEqual(statuses.get("dup_old"), "exclude_exact_duplicate")
        self.assertEqual(sorted([statuses.get("old"), statuses.get("new")]), ["archive_stale", "keep_latest"])


class TestExpV0Synthetic(unittest.TestCase):
    """Exp V0 合成証明の PASS とレポート描画を検証する。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.results = run_v0(trials=400, seed=SEED)

    def test_all_passed(self) -> None:
        self.assertTrue(self.results["assertions"]["all_passed"], json.dumps(self.results["assertions"], ensure_ascii=False))
        self.assertEqual(self.results["api_cost_usd"], 0.0)
        self.assertEqual(self.results["seed"], SEED)

    def test_props_and_boundaries(self) -> None:
        p = self.results["propositions"]
        self.assertGreaterEqual(p["prop1"]["rows"][0]["q_star_vis"], 1)
        self.assertTrue(p["prop2"]["threshold_q_esc"] > 0.7)
        self.assertGreaterEqual(p["prop3"]["risk_difference"], p["prop3"]["preregistered_lower_bound"])
        self.assertLess(p["prop4"]["ood_misplacement_open_set"], 0.25)
        self.assertTrue(self.results["failure_boundaries"]["boundary2_micro_digit_revision"]["failure_boundary_confirmed"])
        self.assertEqual(self.results["failure_boundaries"]["boundary3_strict_privacy"]["external_transmissions"], 0)

    def test_report_renders(self) -> None:
        text = render_report(self.results)
        self.assertIn("Prop 1", text)
        self.assertIn("破綻境界", text)
        self.assertIn("PASS", text)


if __name__ == "__main__":
    unittest.main()
