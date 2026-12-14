# -*- coding: utf-8 -*-
"""M-02: 記憶ストア契約とファイル型実装の契約テスト（ネットワーク不要）。"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from memory_store_contract import (  # noqa: E402
    CycleError,
    FileMemoryStore,
    InvalidEntryError,
    ManifestDecision,
    MemoryEntry,
    MemoryManifest,
    MemoryStore,
    StaleRevisionError,
)


def make_entry(eid: str, text: str = "dummy", **kw) -> MemoryEntry:
    """テスト用のエントリを作る。"""
    return MemoryEntry(id=eid, text=text, **kw)


class TestFileMemoryStoreContract(unittest.TestCase):
    """MemoryStore 契約をファイル型実装で検証する。"""

    def setUp(self) -> None:
        self._td = TemporaryDirectory()
        self.root = Path(self._td.name)
        self.store = FileMemoryStore(self.root)

    def tearDown(self) -> None:
        self._td.cleanup()

    def test_protocol_conformance_and_capabilities(self) -> None:
        self.assertIsInstance(self.store, MemoryStore)
        caps = self.store.capabilities()
        self.assertTrue(caps.bitemporal)
        self.assertTrue(caps.physical_delete)
        self.assertTrue(caps.transactional_apply)

    def test_put_list_read_roundtrip(self) -> None:
        entry = make_entry("m1", "経費上限は 5000 円", topic="経費", source="session-1")
        self.store.put(entry)
        got = self.store.read("m1")
        self.assertIsNotNone(got)
        self.assertEqual(got.text, "経費上限は 5000 円")
        self.assertEqual(got.topic, "経費")
        self.assertEqual([e.id for e in self.store.list_entries()], ["m1"])
        self.assertIsNone(self.store.read("missing"))

    def test_list_excludes_inactive_by_default(self) -> None:
        self.store.put(make_entry("m1"))
        self.store.put(make_entry("m2"))
        manifest = MemoryManifest(revision=0, decisions=[ManifestDecision("m2", "archive")])
        self.store.apply(manifest)
        self.assertEqual([e.id for e in self.store.list_entries()], ["m1"])
        self.assertEqual(sorted(e.id for e in self.store.list_entries(include_inactive=True)), ["m1", "m2"])

    def test_apply_updates_status_and_bumps_revision(self) -> None:
        self.store.put(make_entry("m1"))
        res = self.store.apply(
            MemoryManifest(revision=0, decisions=[ManifestDecision("m1", "archive", superseded_by="m9")])
        )
        self.assertEqual(res["applied"], 1)
        self.assertEqual(res["revision"], 1)
        entry = self.store.read("m1")
        self.assertEqual(entry.status, "archived")
        manifest = json.loads((self.root / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["status"]["m1"]["superseded_by"], "m9")

    def test_apply_rejects_stale_revision(self) -> None:
        self.store.put(make_entry("m1"))
        self.store.apply(MemoryManifest(revision=0, decisions=[ManifestDecision("m1", "keep")]))
        with self.assertRaises(StaleRevisionError):
            self.store.apply(MemoryManifest(revision=0, decisions=[ManifestDecision("m1", "archive")]))

    def test_apply_writes_journal(self) -> None:
        self.store.put(make_entry("m1"))
        self.store.apply(MemoryManifest(revision=0, decisions=[ManifestDecision("m1", "archive")]))
        journal = json.loads((self.root / ".sys1_undo_log.json").read_text(encoding="utf-8"))
        self.assertEqual(journal[-1]["op"], "apply")
        self.assertEqual(journal[-1]["revision_after"], 1)

    def test_logical_delete_excludes_but_keeps_bytes(self) -> None:
        self.store.put(make_entry("m1"))
        res = self.store.delete("m1")
        self.assertEqual(res["deleted"], 1)
        self.assertFalse(res["physical"])
        self.assertEqual(self.store.list_entries(), [])
        self.assertIsNotNone(self.store.read("m1"))  # 本文は残る
        self.assertTrue((self.root / "entries" / "m1.md").exists())

    def test_physical_delete_cascades_derived(self) -> None:
        self.store.put(make_entry("raw", "元の事実"))
        self.store.put(make_entry("summary", "要約", derived_from=["raw"]))
        self.store.put(make_entry("summary2", "要約の要約", derived_from=["summary"]))
        self.store.put(make_entry("other", "無関係"))
        res = self.store.delete("raw", physical=True)
        self.assertTrue(res["physical"])
        self.assertEqual(res["deleted"], 3)
        self.assertEqual(sorted(res["cascade"]), ["summary", "summary2"])
        self.assertIsNone(self.store.read("raw"))
        self.assertIsNone(self.store.read("summary2"))
        self.assertIsNotNone(self.store.read("other"))
        manifest = json.loads((self.root / "manifest.json").read_text(encoding="utf-8"))
        self.assertIn("raw", manifest["tombstones"])

    def test_cycle_detection(self) -> None:
        with self.assertRaises(CycleError):
            self.store.put(make_entry("x", derived_from=["x"]))
        # 前方参照（未存在 ID）は許すが、後から繋ぐと循環になる
        self.store.put(make_entry("a", derived_from=["b"]))
        with self.assertRaises(CycleError):
            self.store.put(make_entry("b", derived_from=["a"]))

    def test_invalid_entries_rejected(self) -> None:
        with self.assertRaises(InvalidEntryError):
            self.store.put(make_entry("bad", text=""))
        with self.assertRaises(InvalidEntryError):
            self.store.put(make_entry("bad2", sensitivity="top-secret"))


    def test_apply_crash_before_manifest_commit(self) -> None:
        self.store.put(make_entry("m1"))
        original = self.store._save_manifest

        def flaky(manifest):
            raise OSError("simulated crash")

        self.store._save_manifest = flaky  # type: ignore[method-assign]
        with self.assertRaises(OSError):
            self.store.apply(MemoryManifest(revision=0, decisions=[ManifestDecision("m1", "archive")]))
        self.store._save_manifest = original  # type: ignore[method-assign]

        rec = self.store.recover()
        self.assertEqual(rec["discarded_apply_records"], 1)
        manifest = json.loads((self.root / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["revision"], 0)  # ディスク上は未変更
        # 復旧後は同じマニフェストを再適用できる
        self.store.apply(MemoryManifest(revision=0, decisions=[ManifestDecision("m1", "archive")]))
        self.assertEqual(self.store.read("m1").status, "archived")

    def test_recover_completes_interrupted_physical_delete(self) -> None:
        self.store.put(make_entry("raw"))
        self.store.put(make_entry("summary", derived_from=["raw"]))
        original = self.store._unlink
        calls = {"n": 0}

        def flaky_unlink(path):
            calls["n"] += 1
            if calls["n"] >= 2:
                raise OSError("simulated crash mid-delete")
            original(path)

        self.store._unlink = flaky_unlink  # type: ignore[method-assign]
        with self.assertRaises(OSError):
            self.store.delete("raw", physical=True)
        self.store._unlink = original  # type: ignore[method-assign]
        remaining = list((self.root / "entries").glob("*.md"))
        self.assertEqual(len(remaining), 1)  # 片方だけ消えている

        rec = self.store.recover()
        self.assertGreaterEqual(rec["completed_deletes"], 1)
        self.assertEqual(list((self.root / "entries").glob("*.md")), [])


if __name__ == "__main__":
    unittest.main()
