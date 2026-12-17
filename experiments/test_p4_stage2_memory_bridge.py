# -*- coding: utf-8 -*-
"""Paper 4 Stage 2: Paper 3 systemone_memory 接続契約のテスト。"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from systemone_gate.memory_bridge import (  # noqa: E402
    active_evidence_entries,
    apply_to_store,
    build_teach_entry,
    build_trust_manifest,
    detect_contradiction,
    undo_last_apply,
)
from systemone_memory.store import FileMemoryStore, MemoryEntry  # noqa: E402


def _entry(eid: str, **kwargs: object) -> MemoryEntry:
    base = dict(id=eid, text=f"text {eid}", topic="estimate", sensitivity="internal", source="s")
    base.update(kwargs)
    return MemoryEntry(**base)  # type: ignore[arg-type]


class TestMemoryBridge(unittest.TestCase):
    """根拠フィルタ・赤入れマニフェスト・矛盾フラグ・Undo 連携。"""

    def test_active_evidence_filters(self) -> None:
        entries = [
            _entry("active1", valid_from="2026-01-01"),
            _entry("old1", status="archived"),
            _entry("future1", valid_from="2027-01-01"),
            _entry("expired1", valid_to="2026-06-01"),
            _entry("conf1", sensitivity="confidential"),
            _entry("superseded1"),
            _entry("newer1", supersedes=["superseded1"], valid_from="2026-12-01"),
        ]
        active = active_evidence_entries(entries, decision_time_iso="2026-12-17", strict_privacy=True)
        ids = [e.id for e in active]
        self.assertEqual(ids, ["active1", "newer1"])
        relaxed = active_evidence_entries(entries, decision_time_iso="2026-12-17", strict_privacy=False)
        self.assertIn("conf1", [e.id for e in relaxed])
        self.assertEqual([e.id for e in active_evidence_entries(entries, decision_time_iso="2026-12-17", topic="x")], [])

    def test_teach_entry_and_manifest_roundtrip_with_undo(self) -> None:
        entry = build_teach_entry(
            entry_id="teach_1",
            text="押印必須の指摘",
            rationale="押印がないため否認相当",
            source="human:reviewer",
            topic="estimate",
            valid_from="2026-12-17",
        )
        self.assertEqual(entry.extra["rationale"], "押印がないため否認相当")
        stored = _entry("stored_1", text="既存ルール")
        manifest = build_trust_manifest(
            revision=0,
            decisions=[
                {"entry_id": "stored_1", "action": "archive", "superseded_by": "teach_1", "reason": "旧版"},
                {"entry_id": "teach_1", "action": "keep", "reason": "新ルール"},
            ],
        )
        self.assertEqual(len(manifest.decisions), 2)
        with tempfile.TemporaryDirectory() as tmp:
            store = FileMemoryStore(Path(tmp))
            store.put(stored)
            store.put(entry)
            applied = apply_to_store(store, manifest)
            self.assertGreaterEqual(applied.get("applied", 0), 1)
            undone = undo_last_apply(store)
            self.assertGreaterEqual(undone.get("restored", 0), 1)

    def test_contradiction_threshold_and_invalid_manifest(self) -> None:
        self.assertTrue(detect_contradiction(0.2))
        self.assertFalse(detect_contradiction(0.15))
        with self.assertRaises(ValueError):
            build_trust_manifest(0, [{"entry_id": "x", "action": "invalid"}])


if __name__ == "__main__":
    unittest.main()
