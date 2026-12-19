# -*- coding: utf-8 -*-
"""Issue #2: confirmed triage moves must go through the journaled MCP tool."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from systemone_pathfinder.config import PathfinderConfig
from systemone_pathfinder.mcp_server import TOOLS_SCHEMA, handle_jsonrpc_message
from systemone_pathfinder.ux_ops import apply_explicit_moves, undo_last_transaction


def _cfg() -> PathfinderConfig:
    return PathfinderConfig(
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


def _call(cfg: PathfinderConfig, name: str, arguments: dict) -> dict:
    resp = handle_jsonrpc_message(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        },
        cfg,
    )
    assert resp is not None
    return json.loads(resp["result"]["content"][0]["text"])


class TestV031ApplyTriageMoves(unittest.TestCase):
    """Issue #2: apply_triage_moves と Undo ジャーナルの自動検証。"""

    def test_apply_explicit_moves_then_undo_restores_everything(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            inbox = root / "inbox"
            inbox.mkdir()
            target = root / "target" / "料理"
            target.mkdir(parents=True)
            a = inbox / "a.txt"
            b = inbox / "b.txt"
            a.write_text("a", encoding="utf-8")
            b.write_text("b", encoding="utf-8")
            journal = root / ".sys1_undo_log.json"

            summary = apply_explicit_moves(
                [{"src": str(a), "dst_dir": str(target)}, {"src": str(b), "dst_dir": str(target)}],
                journal,
            )
            self.assertEqual(summary.moved_count, 2)
            self.assertEqual(summary.errors, [])
            self.assertTrue(journal.exists())
            self.assertFalse(a.exists())
            self.assertTrue((target / "a.txt").exists())

            undone = undo_last_transaction(journal)
            self.assertTrue(undone["ok"])
            self.assertEqual(undone["restored_count"], 2)
            self.assertTrue(a.exists() and b.exists())
            self.assertFalse((target / "a.txt").exists())

    def test_apply_explicit_moves_skips_invalid_paths_without_journal(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            target = root / "target"
            target.mkdir()
            journal = root / ".sys1_undo_log.json"

            summary = apply_explicit_moves(
                [{"src": str(root / "missing.txt"), "dst_dir": str(target)}],
                journal,
            )
            self.assertEqual(summary.moved_count, 0)
            self.assertEqual(summary.skipped_count, 1)
            self.assertEqual(len(summary.errors), 1)
            self.assertFalse(journal.exists())

    def test_apply_explicit_moves_avoids_overwriting(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            inbox = root / "inbox"
            inbox.mkdir()
            target = root / "target"
            target.mkdir()
            (target / "a.txt").write_text("existing", encoding="utf-8")
            a = inbox / "a.txt"
            a.write_text("new", encoding="utf-8")
            journal = root / ".sys1_undo_log.json"

            summary = apply_explicit_moves([{"src": str(a), "dst_dir": str(target)}], journal)
            self.assertEqual(summary.moved_count, 1)
            self.assertTrue(summary.moves[0]["dst"].endswith("a_1.txt"))
            self.assertEqual((target / "a.txt").read_text(encoding="utf-8"), "existing")

    def test_mcp_catalog_exposes_apply_triage_moves(self) -> None:
        names = {tool["name"] for tool in TOOLS_SCHEMA}
        self.assertIn("apply_triage_moves", names)

    def test_mcp_dry_run_returns_ready_to_apply_moves(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            inbox = root / "inbox"
            inbox.mkdir()
            (inbox / "レシピ.txt").write_text("カレーの作り方。", encoding="utf-8")
            target = root / "target"
            (target / "料理").mkdir(parents=True)

            out = _call(_cfg(), "triage_files", {"inbox_dir": str(inbox), "target_root": str(target)})
            self.assertFalse(out["applied"])
            self.assertIn("ready_to_apply_moves", out)
            for move in out["ready_to_apply_moves"]:
                self.assertEqual(set(move), {"src", "dst_dir"})

    def test_mcp_apply_triage_moves_is_journaled(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            inbox = root / "inbox"
            inbox.mkdir()
            target = root / "target" / "料理"
            target.mkdir(parents=True)
            f = inbox / "レシピ.txt"
            f.write_text("カレーの作り方。", encoding="utf-8")
            journal = root / ".sys1_undo_log.json"

            preview = _call(
                _cfg(),
                "triage_files",
                {
                    "inbox_dir": str(inbox),
                    "target_root": str(root / "target"),
                    "journal_path": str(journal),
                },
            )
            self.assertIn("plan_token", preview)
            out = _call(
                _cfg(),
                "apply_triage_moves",
                {
                    "moves": preview["ready_to_apply_moves"],
                    "plan_token": preview["plan_token"],
                    "journal_path": str(journal),
                },
            )
            self.assertEqual(out["moved_count"], 1)
            self.assertTrue(journal.exists())

            undone = _call(_cfg(), "undo_triage", {"journal_path": str(journal)})
            self.assertTrue(undone["ok"])
            self.assertEqual(undone["restored_count"], 1)
            self.assertTrue(f.exists())


if __name__ == "__main__":
    unittest.main()
