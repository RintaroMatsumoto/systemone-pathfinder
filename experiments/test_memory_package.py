# -*- coding: utf-8 -*-
"""systemone_memory パッケージ（3 ツール MCP・ストア Undo・ローダー）のテスト。"""

from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from systemone_memory import (  # noqa: E402
    FileMemoryStore,
    ManifestDecision,
    MemoryEntry,
    MemoryManifest,
    load_directory_entries,
)
from systemone_memory.mcp_server import handle_jsonrpc_message  # noqa: E402


class TestLoaders(unittest.TestCase):
    """記憶ディレクトリの読み込み。"""

    def test_load_directory_entries(self) -> None:
        with TemporaryDirectory() as td:
            root = Path(td)
            (root / "sub").mkdir()
            (root / "a.md").write_text("hello memory", encoding="utf-8")
            (root / "sub" / "b.txt").write_text("nested note", encoding="utf-8")
            (root / "image.png").write_bytes(b"\x89PNG")
            (root / "empty.txt").write_text("  ", encoding="utf-8")
            entries = load_directory_entries(root)
            self.assertEqual(len(entries), 2)
            ids = {e.id for e in entries}
            self.assertIn("a.md", ids)
            self.assertIn("sub__b.txt", ids)


class TestStoreUndo(unittest.TestCase):
    """適用の巻き戻し。"""

    def test_undo_last_apply(self) -> None:
        with TemporaryDirectory() as td:
            store = FileMemoryStore(Path(td))
            store.put(MemoryEntry(id="m1", text="x"))
            store.apply(MemoryManifest(revision=0, decisions=[ManifestDecision("m1", "archive")]))
            self.assertEqual(store.read("m1").status, "archived")
            res = store.undo_last_apply()
            self.assertEqual(res["restored"], 1)
            self.assertEqual(store.read("m1").status, "active")


class TestMcpServer(unittest.TestCase):
    """3 ツール MCP サーバー。"""

    def test_tools_list(self) -> None:
        resp = handle_jsonrpc_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        assert resp is not None
        names = {t["name"] for t in resp["result"]["tools"]}
        self.assertEqual(
            names,
            {"curate_memory", "memory_calibrate", "memory_manifest", "undo_memory", "purge_memory"},
        )
        for tool in resp["result"]["tools"]:
            self.assertIn("annotations", tool)

    def test_manifest_tool(self) -> None:
        with TemporaryDirectory() as td:
            p = Path(td) / "m.json"
            p.write_text(
                json.dumps({"revision": 3, "decisions": [{"entry_id": "a", "action": "keep"}, {"entry_id": "b", "action": "archive"}]}),
                encoding="utf-8",
            )
            resp = handle_jsonrpc_message(
                {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "memory_manifest", "arguments": {"path": str(p)}}}
            )
            assert resp is not None
            data = json.loads(resp["result"]["content"][0]["text"])
            self.assertEqual(data["revision"], 3)
            self.assertEqual(data["actions"], {"keep": 1, "archive": 1})

    def test_undo_tool(self) -> None:
        with TemporaryDirectory() as td:
            store = FileMemoryStore(Path(td))
            store.put(MemoryEntry(id="m1", text="x"))
            store.apply(MemoryManifest(revision=0, decisions=[ManifestDecision("m1", "exclude")]))
            resp = handle_jsonrpc_message(
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "undo_memory", "arguments": {"store_dir": td}}}
            )
            assert resp is not None
            data = json.loads(resp["result"]["content"][0]["text"])
            self.assertEqual(data["restored"], 1)

    def test_curate_tool_with_mock_provider(self) -> None:
        with TemporaryDirectory() as td, mock.patch.dict(os.environ):
            os.environ["DECIDER_PROVIDER"] = "mock"
            root = Path(td)
            (root / "m1.md").write_text("経費精算規程 第1版: 上限は 1000 円。", encoding="utf-8")
            (root / "m2.md").write_text("経費精算規程 改定: 上限は 2000 円。", encoding="utf-8")
            resp = handle_jsonrpc_message(
                {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "curate_memory", "arguments": {"directory": str(root)}}}
            )
            assert resp is not None
            data = json.loads(resp["result"]["content"][0]["text"])
            self.assertIn("stats", data)
            self.assertIn("manifest", data)
            self.assertEqual(data["stats"]["stage3_temporal_mode"], "prompt")

    def test_curate_tool_metadata_only_mode(self) -> None:
        with TemporaryDirectory() as td, mock.patch.dict(os.environ):
            os.environ["DECIDER_PROVIDER"] = "mock"
            root = Path(td)
            (root / "m1.md").write_text("経費精算規程: 上限は 1000 円です。", encoding="utf-8")
            (root / "m2.md").write_text("経費精算規程: 上限は 2000 円です。", encoding="utf-8")
            resp = handle_jsonrpc_message(
                {
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "tools/call",
                    "params": {
                        "name": "curate_memory",
                        "arguments": {"directory": str(root), "temporal_mode": "metadata_only"},
                    },
                }
            )
            assert resp is not None
            data = json.loads(resp["result"]["content"][0]["text"])
            self.assertEqual(data["stats"]["stage3_temporal_mode"], "metadata_only")
            self.assertEqual(data["stats"]["stage3_local_api_calls"], 0)


class TestCli(unittest.TestCase):
    """CLI のスモーク。"""

    def test_manifest_cli(self) -> None:
        from systemone_memory.cli import main

        with TemporaryDirectory() as td:
            p = Path(td) / "m.json"
            p.write_text(
                json.dumps({"manifest": {"revision": 1, "decisions": [{"entry_id": "a", "action": "keep"}]}}),
                encoding="utf-8",
            )
            self.assertEqual(main(["manifest", "--path", str(p), "--json"]), 0)

    def test_undo_cli(self) -> None:
        from systemone_memory.cli import main

        with TemporaryDirectory() as td:
            store = FileMemoryStore(Path(td))
            store.put(MemoryEntry(id="m1", text="x"))
            store.apply(MemoryManifest(revision=0, decisions=[ManifestDecision("m1", "archive")]))
            self.assertEqual(main(["undo", "--store", td]), 0)
            self.assertEqual(store.read("m1").status, "active")


if __name__ == "__main__":
    unittest.main()
