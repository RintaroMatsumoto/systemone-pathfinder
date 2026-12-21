# -*- coding: utf-8 -*-
"""v0.10.1 MCP プロトコル耐性・UI/UX 整合・LAN ローカル判定・Q3 修正 回帰テスト。"""

from __future__ import annotations

import json
import os
import struct
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from systemone_gate.mcp_server import handle_jsonrpc_message as gate_handle
from systemone_memory.mcp_server import handle_jsonrpc_message as mem_handle
from systemone_pathfinder.capabilities import (
    build_capability_report,
    infer_model_capabilities,
    is_local_endpoint,
    is_private_lan_endpoint,
    resolve_quadrant,
)
from systemone_pathfinder.config import load_config
from systemone_pathfinder.mcp_server import handle_jsonrpc_message as core_handle
from systemone_pathfinder.sys1_cli import _format_doctor_text
from systemone_pathfinder.unified_mcp import (
    execute_unified_tool,
    handle_unified_jsonrpc_message,
)
from systemone_pathfinder.ux_ops import format_skipped_media_note, load_directory_items_report

ROOT = Path(__file__).resolve().parent.parent


def _mock_cfg():
    return replace(load_config(), provider="mock", model="mock", endpoint="")


def _minimal_jpeg_bytes(width: int, height: int) -> bytes:
    """SOF0 セグメントのみ持つ最小 JPEG ヘッダバイト列（stdlib のみ）。"""
    sof0_payload = struct.pack(">BHHB", 8, height, width, 1) + b"\x01\x11\x00"
    sof0 = b"\xff\xc0" + struct.pack(">H", len(sof0_payload) + 2) + sof0_payload
    return b"\xff\xd8" + sof0 + b"\xff\xd9"


class TestV0101McpProtocolHardening(unittest.TestCase):
    """全 4 MCP サーバーのクラッシュ耐性・通知準拠・ネゴシエーション・構造化応答検証。"""

    def test_protocol_version_negotiation_and_capabilities(self) -> None:
        cfg = _mock_cfg()
        for requested, expected in (
            ("2025-06-18", "2025-06-18"),
            ("2025-03-26", "2025-03-26"),
            ("2024-11-05", "2024-11-05"),
            ("2099-01-01", "2025-06-18"),
            (None, "2024-11-05"),
        ):
            params = {"protocolVersion": requested} if requested is not None else {}
            resp = handle_unified_jsonrpc_message(
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": params},
                cfg,
            )
            assert resp is not None
            self.assertEqual(resp["result"]["protocolVersion"], expected)
            self.assertEqual(resp["result"]["capabilities"], {"tools": {"listChanged": False}})

    def test_non_dict_and_notification_safety_across_all_four_handlers(self) -> None:
        cfg = _mock_cfg()
        handlers = [
            ("unified", lambda m: handle_unified_jsonrpc_message(m, cfg)),
            ("core", lambda m: core_handle(m, cfg)),
            ("memory", lambda m: mem_handle(m, cfg=cfg)),
            ("gate", lambda m: gate_handle(m, cfg=cfg)),
        ]
        for name, fn in handlers:
            # 非 dict JSON でもクラッシュせず -32600 を返す
            for bad_msg in ([], [1, 2], None, 123, "hello"):
                resp = fn(bad_msg)
                self.assertIsNotNone(resp, f"{name} returned None for {bad_msg!r}")
                assert resp is not None
                self.assertEqual(resp["error"]["code"], -32600, f"{name} bad code for {bad_msg!r}")

            # 未知通知（id なし）には一切応答しない
            for notif in (
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "method": "notifications/roots/list_changed"},
                {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 1}},
            ):
                self.assertIsNone(fn(notif), f"{name} responded to notification {notif}")

            # 未知ツールは JSON-RPC -32602
            unk = fn({"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": "no_such", "arguments": {}}})
            assert unk is not None
            self.assertEqual(unk["error"]["code"], -32602, f"{name} unknown tool code")

    def test_stdio_subprocess_survives_malformed_and_array_json(self) -> None:
        cmds = [
            ("unified", [sys.executable, "-m", "systemone_pathfinder.sys1_cli", "mcp", "--provider", "mock"]),
            ("core", [sys.executable, "-m", "systemone_pathfinder.cli", "mcp", "--provider", "mock"]),
            ("memory", [sys.executable, "-m", "systemone_memory.cli", "mcp"]),
            ("gate", [sys.executable, "-m", "systemone_gate.cli", "mcp"]),
        ]
        stdin_lines = "\n".join(
            [
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}),
                json.dumps({"jsonrpc": "2.0", "method": "notifications/roots/list_changed"}),
                "{broken json",
                "[]",
                "null",
                json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping"}),
            ]
        ) + "\n"
        env = dict(os.environ)
        env["PYTHONPATH"] = str(ROOT / "src")
        for label, cmd in cmds:
            proc = subprocess.run(
                cmd,
                input=stdin_lines.encode("utf-8"),
                capture_output=True,
                timeout=30,
                check=False,
                env=env,
            )
            self.assertEqual(proc.returncode, 0, f"{label} crashed: {proc.stderr.decode('utf-8', errors='replace')}")
            out = [json.loads(line) for line in proc.stdout.decode("utf-8").splitlines() if line.strip()]
            # initialize(1), parse_error(-32700), array(-32600), null(-32600), ping(2) = 5 件（通知は無応答）
            self.assertEqual(len(out), 5, f"{label} unexpected responses: {out}")
            self.assertEqual(out[0]["id"], 1)
            self.assertEqual(out[0]["result"]["protocolVersion"], "2025-06-18")
            self.assertEqual(out[1]["error"]["code"], -32700)
            self.assertEqual(out[2]["error"]["code"], -32600)
            self.assertEqual(out[3]["error"]["code"], -32600)
            self.assertEqual(out[4], {"jsonrpc": "2.0", "id": 2, "result": {}})

    def test_structured_content_and_is_error_semantics(self) -> None:
        cfg = _mock_cfg()
        ok_resp = handle_unified_jsonrpc_message(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "sys1_capabilities", "arguments": {}}},
            cfg,
        )
        assert ok_resp is not None
        self.assertFalse(ok_resp["result"]["isError"])
        self.assertIsInstance(ok_resp["result"]["structuredContent"], dict)
        self.assertIn("routing", ok_resp["result"]["structuredContent"])

        # 業務エラー（存在しないフォルダ）はプロトコル異常ではなく result.isError=True
        err_resp = handle_unified_jsonrpc_message(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "search_tree", "arguments": {"query": "x", "root": "Z:/no_such_dir_v0101"}},
            },
            cfg,
        )
        assert err_resp is not None
        self.assertIn("result", err_resp)
        self.assertTrue(err_resp["result"]["isError"])
        self.assertFalse(err_resp["result"]["structuredContent"]["ok"])
        self.assertIn("ux_summary", err_resp["result"]["structuredContent"])

        # PlanToken 拒否（ok=False, error_code=UNPREVIEWED_APPLY_DISABLED）も isError=True
        with tempfile.TemporaryDirectory() as td:
            deny_resp = handle_unified_jsonrpc_message(
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {
                        "name": "triage_files",
                        "arguments": {"inbox_dir": td, "target_root": td, "apply": True},
                    },
                },
                cfg,
            )
            assert deny_resp is not None
            self.assertTrue(deny_resp["result"]["isError"])
            self.assertEqual(
                deny_resp["result"]["structuredContent"]["error_code"],
                "UNPREVIEWED_APPLY_DISABLED",
            )


class TestV0101CapabilitiesAndUxPolish(unittest.TestCase):
    """Q3 整合・LAN ローカル判定・CLI 文言分離・メディア案内の回帰テスト。"""

    def test_q3_without_internal_system2_recommends_none_consistently(self) -> None:
        mm_caps = infer_model_capabilities("gemini", "gemini-decision-2", "https://generativelanguage.googleapis.com")
        q3_no_s2 = resolve_quadrant(mm_caps, caller_modalities=("text",), system2_configured=False)
        self.assertEqual(q3_no_s2.quadrant, "Q3_MM_DECIDER__TEXT_LLM")
        self.assertEqual(q3_no_s2.recommended_gate_escalation_mode, "none")
        self.assertIn("escalation_mode='none'", q3_no_s2.summary_ja)

        q3_with_s2 = resolve_quadrant(mm_caps, caller_modalities=("text",), system2_configured=True)
        self.assertEqual(q3_with_s2.recommended_gate_escalation_mode, "internal")
        self.assertIn("escalation_mode='internal'", q3_with_s2.summary_ja)

    def test_private_lan_detection_and_local_only_override(self) -> None:
        self.assertTrue(is_private_lan_endpoint("http://192.168.1.50:8001"))
        self.assertTrue(is_private_lan_endpoint("http://10.0.0.12:8001"))
        self.assertTrue(is_private_lan_endpoint("http://100.80.1.2:8001"))
        self.assertTrue(is_private_lan_endpoint("http://mac-mini.local:8001"))
        self.assertFalse(is_private_lan_endpoint("http://127.0.0.1:8001"))
        self.assertFalse(is_private_lan_endpoint("https://generativelanguage.googleapis.com"))

        with mock.patch.dict(os.environ, {"DECIDER_LOCAL_ONLY": ""}, clear=False):
            self.assertFalse(is_local_endpoint("systemone", "http://192.168.1.50:8001"))
            cfg_lan = replace(_mock_cfg(), provider="systemone", model="strands-decider-e2b", endpoint="http://192.168.1.50:8001")
            rep = build_capability_report(cfg_lan, caller_modalities=("text",))
            self.assertTrue(rep["environment"]["private_lan_detected"])
            self.assertIn("DECIDER_LOCAL_ONLY=true", str(rep["environment"]["local_network_hint"]))
            doc_txt = _format_doctor_text(rep)
            self.assertIn("DECIDER_LOCAL_ONLY=true", doc_txt)

        with mock.patch.dict(os.environ, {"DECIDER_LOCAL_ONLY": "true"}):
            self.assertTrue(is_local_endpoint("systemone", "http://192.168.1.50:8001"))
            # 公開クラウドホストは DECIDER_LOCAL_ONLY=true でも絶対にローカル扱いしない（Fail-Closed）
            self.assertFalse(is_local_endpoint("gemini", "https://generativelanguage.googleapis.com"))
            self.assertFalse(is_local_endpoint("systemone", "https://opencode.ai/inference/go"))
            cfg_lan = replace(_mock_cfg(), provider="systemone", model="strands-decider-e2b", endpoint="http://192.168.1.50:8001")
            rep2 = build_capability_report(cfg_lan, caller_modalities=("text",))
            self.assertTrue(rep2["decider"]["local_only"])
            self.assertIsNone(rep2["environment"]["local_network_hint"])

    def test_mcp_ux_messages_have_no_cli_flags_or_commands(self) -> None:
        cfg = _mock_cfg()
        cli_tokens = ("--apply", "--calibration", "sys1-find undo", "sys1-gate undo", "sys1-memory")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # 1. gate_init_bundle preview
            r_init = execute_unified_tool(
                "gate_init_bundle",
                {"bundle_id": "demo", "criteria": ["Has date"], "out_path": str(root / "b.json"), "dry_run": True},
                cfg,
            )
            # 2. gate_teach preview + apply
            store = root / "gstore"
            r_teach_dry = execute_unified_tool(
                "gate_teach",
                {"store_dir": str(store), "text": "押印必須", "rationale": "監査要件", "source": "rev", "dry_run": True},
                cfg,
            )
            r_teach_app = execute_unified_tool(
                "gate_teach",
                {"store_dir": str(store), "text": "押印必須", "rationale": "監査要件", "source": "rev", "dry_run": False},
                cfg,
            )
            # 3. memory_calibrate preview (20 records)
            recs = [{"id": f"m{i}", "risk_score": 0.1 if i < 5 else 0.9, "still_valid": i >= 5} for i in range(20)]
            r_mcal = execute_unified_tool(
                "memory_calibrate",
                {"records": recs, "out_path": str(root / "cal.json"), "dry_run": True},
                cfg,
            )
            # 4. triage preview -> apply_triage_moves
            inbox = root / "inbox"
            target = root / "target"
            inbox.mkdir()
            (target / "docs").mkdir(parents=True)
            (inbox / "a.md").write_text("API documentation guide", encoding="utf-8")
            (target / "docs" / "ref.md").write_text("API guide", encoding="utf-8")
            r_prev = execute_unified_tool(
                "triage_files",
                {"inbox_dir": str(inbox), "target_root": str(target), "apply": False},
                cfg,
            )
            moves = r_prev.get("ready_to_apply_moves") or []
            if moves:
                r_app = execute_unified_tool(
                    "apply_triage_moves",
                    {"moves": moves, "plan_token": r_prev["plan_token"], "journal_path": str(root / "undo.json")},
                    cfg,
                )
            else:
                r_app = {}

            for label, payload in (
                ("gate_init_bundle", r_init),
                ("gate_teach_dry", r_teach_dry),
                ("gate_teach_apply", r_teach_app),
                ("memory_calibrate", r_mcal),
                ("apply_triage_moves", r_app),
            ):
                joined = " ".join(
                    str(payload.get(k, "")) for k in ("ux_summary", "next_step_hint", "undo_hint")
                )
                for tok in cli_tokens:
                    self.assertNotIn(tok, joined, f"CLI token {tok!r} leaked into MCP {label}: {joined}")

    def test_skipped_media_note_and_jpeg_low_res_filter(self) -> None:
        note_mm = format_skipped_media_note(
            {".png": 2},
            include_media_requested="false",
            decider_multimodal=True,
        )
        self.assertIn("include_media='auto'", note_mm)
        self.assertIn("gate_evaluate", note_mm)

        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / "tiny.jpg").write_bytes(_minimal_jpeg_bytes(200, 150))
            (d / "ok.jpg").write_bytes(_minimal_jpeg_bytes(800, 600))
            caps = infer_model_capabilities("mock", "mock", "")
            items, report = load_directory_items_report(d, include_media="auto", capabilities=caps)
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0].title, "ok.jpg")
            self.assertEqual(report["skipped_low_resolution"], ["tiny.jpg"])

    def test_memory_manifest_resilient_to_missing_action_field(self) -> None:
        cfg = _mock_cfg()
        with tempfile.TemporaryDirectory() as td:
            mp = Path(td) / "manifest.json"
            mp.write_text(json.dumps({"revision": 1, "decisions": [{"entry_id": "x"}]}), encoding="utf-8")
            out = execute_unified_tool("memory_manifest", {"path": str(mp)}, cfg)
            self.assertEqual(out["actions"].get("unknown"), 1)

    def test_mcp_app_ui_resource_and_metadata_opt_in(self) -> None:
        cfg = _mock_cfg()
        with tempfile.TemporaryDirectory() as td:
            html_file = Path(td) / "app.html"
            html_file.write_text("<!doctype html><html><body>System 1 UI</body></html>", encoding="utf-8")

            init_ui = handle_unified_jsonrpc_message(
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                cfg,
                ui_html_path=html_file,
            )
            assert init_ui is not None
            self.assertIn("resources", init_ui["result"]["capabilities"])

            listed = handle_unified_jsonrpc_message(
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                cfg,
                ui_html_path=html_file,
            )
            assert listed is not None
            tools = listed["result"]["tools"]
            self.assertEqual(len(tools), 21)
            for t in tools:
                self.assertEqual(t["_meta"]["ui"]["resourceUri"], "ui://systemone/app.html")
            cap = next(t for t in tools if t["name"] == "sys1_capabilities")
            self.assertIn("com.google.antigravity/ui", cap["_meta"])

            res_list = handle_unified_jsonrpc_message(
                {"jsonrpc": "2.0", "id": 3, "method": "resources/list"},
                cfg,
                ui_html_path=html_file,
            )
            assert res_list is not None
            self.assertEqual(res_list["result"]["resources"][0]["uri"], "ui://systemone/app.html")
            self.assertEqual(res_list["result"]["resources"][0]["mimeType"], "text/html;profile=mcp-app")

            res_read = handle_unified_jsonrpc_message(
                {"jsonrpc": "2.0", "id": 4, "method": "resources/read", "params": {"uri": "ui://systemone/app.html"}},
                cfg,
                ui_html_path=html_file,
            )
            assert res_read is not None
            self.assertIn("System 1 UI", res_read["result"]["contents"][0]["text"])

            res_404 = handle_unified_jsonrpc_message(
                {"jsonrpc": "2.0", "id": 5, "method": "resources/read", "params": {"uri": "ui://unknown"}},
                cfg,
                ui_html_path=html_file,
            )
            assert res_404 is not None
            self.assertEqual(res_404["error"]["code"], -32002)


if __name__ == "__main__":
    unittest.main()
