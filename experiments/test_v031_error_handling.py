# -*- coding: utf-8 -*-
"""Issue #9: search_tree missing root / empty hint and friendly bisect_history errors."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from systemone_pathfinder.config import PathfinderConfig
from systemone_pathfinder.mcp_server import handle_jsonrpc_message


def _cfg() -> PathfinderConfig:
    return PathfinderConfig(
        provider="mock",
        endpoint="",
        model="mock",
        api_key="",
        timeout_sec=5.0,
        temperature=1.0,
        prob_epsilon=1e-6,
        stop_threshold=0.99,
        max_expansions=10,
        max_depth=4,
    )


class TestV031ErrorHandling(unittest.TestCase):
    """Issue #9: search_tree / bisect_history のエラー親切化と空結果ヒントの自動検証。"""

    def test_search_tree_missing_root_returns_explicit_error(self) -> None:
        resp = handle_jsonrpc_message(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "search_tree",
                    "arguments": {"query": "test", "root": "Z:/definitely_nonexistent_dir_xyz_999"},
                },
            },
            _cfg(),
        )
        assert resp is not None
        self.assertIn("result", resp)
        self.assertTrue(resp["result"]["isError"])
        payload = json.loads(resp["result"]["content"][0]["text"])
        self.assertFalse(payload["ok"])
        self.assertIn("Directory not found", payload["error"])
        self.assertIn("ux_summary", payload)

    def test_search_tree_empty_result_includes_bilingual_hint(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "notes.txt").write_text("unrelated content", encoding="utf-8")
            resp = handle_jsonrpc_message(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": "search_tree",
                        "arguments": {"query": "量子暗号プロトコル", "root": str(root)},
                    },
                },
                _cfg(),
            )
            assert resp is not None
            self.assertIn("result", resp)
            payload = json.loads(resp["result"]["content"][0]["text"])
            self.assertEqual(payload["targets"], [])
            self.assertIn("hint", payload)
            self.assertIn("日英併記", payload["hint"])

    def test_bisect_history_missing_file_returns_friendly_message(self) -> None:
        resp = handle_jsonrpc_message(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "bisect_history",
                    "arguments": {"query": "latency drop", "file_path": "nonexistent_changelog_999.md"},
                },
            },
            _cfg(),
        )
        assert resp is not None
        self.assertIn("result", resp)
        self.assertTrue(resp["result"]["isError"])
        payload = json.loads(resp["result"]["content"][0]["text"])
        msg = payload["error"]
        self.assertIn("指定したファイルが見つかりません", msg)
        self.assertNotIn("Errno 2", msg)
        self.assertIn("ux_summary", payload)


if __name__ == "__main__":
    unittest.main()
