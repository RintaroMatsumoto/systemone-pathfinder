# -*- coding: utf-8 -*-
"""Issue #2: confirmed triage moves must go through the journaled MCP tool."""
import json
import tempfile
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


def test_apply_explicit_moves_then_undo_restores_everything() -> None:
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
        assert summary.moved_count == 2
        assert summary.errors == []
        assert journal.exists()
        assert not a.exists() and (target / "a.txt").exists()

        undone = undo_last_transaction(journal)
        assert undone["ok"] is True
        assert undone["restored_count"] == 2
        assert a.exists() and b.exists()
        assert not (target / "a.txt").exists()


def test_apply_explicit_moves_skips_invalid_paths_without_journal() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        target = root / "target"
        target.mkdir()
        journal = root / ".sys1_undo_log.json"

        summary = apply_explicit_moves(
            [{"src": str(root / "missing.txt"), "dst_dir": str(target)}],
            journal,
        )
        assert summary.moved_count == 0
        assert summary.skipped_count == 1
        assert len(summary.errors) == 1
        assert not journal.exists()


def test_apply_explicit_moves_avoids_overwriting() -> None:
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
        assert summary.moved_count == 1
        assert summary.moves[0]["dst"].endswith("a_1.txt")
        assert (target / "a.txt").read_text(encoding="utf-8") == "existing"


def test_mcp_catalog_exposes_apply_triage_moves() -> None:
    names = {tool["name"] for tool in TOOLS_SCHEMA}
    assert "apply_triage_moves" in names


def test_mcp_dry_run_returns_ready_to_apply_moves() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        inbox = root / "inbox"
        inbox.mkdir()
        (inbox / "レシピ.txt").write_text("カレーの作り方。", encoding="utf-8")
        target = root / "target"
        (target / "料理").mkdir(parents=True)

        out = _call(_cfg(), "triage_files", {"inbox_dir": str(inbox), "target_root": str(target)})
        assert out["applied"] is False
        assert "ready_to_apply_moves" in out
        for move in out["ready_to_apply_moves"]:
            assert set(move) == {"src", "dst_dir"}


def test_mcp_apply_triage_moves_is_journaled() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        inbox = root / "inbox"
        inbox.mkdir()
        target = root / "target" / "料理"
        target.mkdir(parents=True)
        f = inbox / "レシピ.txt"
        f.write_text("カレーの作り方。", encoding="utf-8")
        journal = root / ".sys1_undo_log.json"

        out = _call(_cfg(), "apply_triage_moves", {
            "moves": [{"src": str(f), "dst_dir": str(target)}],
            "journal_path": str(journal),
        })
        assert out["moved_count"] == 1
        assert journal.exists()

        undone = _call(_cfg(), "undo_triage", {"journal_path": str(journal)})
        assert undone["ok"] is True
        assert undone["restored_count"] == 1
        assert f.exists()
