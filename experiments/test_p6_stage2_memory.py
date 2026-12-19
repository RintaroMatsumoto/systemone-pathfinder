# -*- coding: utf-8 -*-
"""Paper 6 Stage 2 テスト: マルチモーダル記憶・purge DAG・堅牢化 transition Bisect。"""

from __future__ import annotations

import contextlib
import io
import json
import struct
import sys
import unittest
import zlib
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Dict, List, Sequence

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from systemone_memory import (  # noqa: E402
    FileMemoryStore,
    MemoryEntry,
    curate_memory,
    load_directory_entries,
    purge,
)
from systemone_memory.cli import main as memory_cli_main  # noqa: E402
from systemone_memory.mcp_server import execute_tool as execute_memory_tool  # noqa: E402
from systemone_pathfinder.binary_bayes import ProbabilisticBinarySearch  # noqa: E402
from systemone_pathfinder.capabilities import (  # noqa: E402
    build_capability_report,
    infer_model_capabilities,
)
from systemone_pathfinder.client import (  # noqa: E402
    ContentPart,
    MockDecisionClient,
    SystemOneResponse,
    content_kinds,
    state_to_text,
)
from systemone_pathfinder.config import PathfinderConfig  # noqa: E402
from systemone_pathfinder.sys1_cli import main as sys1_main  # noqa: E402
from systemone_pathfinder.unified_mcp import (  # noqa: E402
    execute_unified_tool,
    get_unified_tools_schema,
)


def _png(path: Path, width: int, height: int, color: tuple[int, int, int] = (240, 240, 240)) -> None:
    """Pillow ?????????? RGB PNG ??????CI ???????????"""
    raw = b"".join(b"\x00" + bytes(color) * width for _ in range(height))

    def _chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    png = b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(raw, 1)) + _chunk(b"IEND", b"")
    path.write_bytes(png)


class _RecordingClient:
    """呼び出し state と ContentPart 種別を記録する decide クライアント。"""

    def __init__(self, noul: float = 0.9) -> None:
        self.noul = noul
        self.calls: List[Dict[str, Any]] = []

    def decide(self, state: Any, questions: Dict[str, Dict[str, Any]]) -> SystemOneResponse:
        kinds = content_kinds(state)
        self.calls.append({"kinds": kinds, "questions": list(questions.keys()), "text": state_to_text(state)})
        answers: Dict[str, Dict[str, Any]] = {}
        for qid, spec in questions.items():
            if spec.get("type") == "choice":
                crit = list((spec.get("criteria") or {}).keys())
                answers[qid] = {"choice": crit[0] if crit else "A", "confidence": 0.9}
            else:
                answers[qid] = {"noul": self.noul, "probability": self.noul, "confidence": self.noul}
        return SystemOneResponse(answers=answers, latency_ms=1.0)


class TestMemoryEntryMediaFields(unittest.TestCase):
    def test_defaults_and_json_roundtrip(self) -> None:
        e = MemoryEntry(id="m1", text="ordinary text memory entry")
        self.assertIsNone(e.media_ref)
        self.assertEqual(e.media_sha256, "")
        self.assertEqual(e.media_kind, "")
        self.assertIsNone(e.frame_index)
        self.assertEqual(e.content_parts, ())
        d = e.to_dict()
        self.assertIn("media_ref", d)
        self.assertNotIn("content_parts", d)
        e2 = MemoryEntry(
            id="m2",
            text="visual memory entry",
            media_ref="media/frame_001.png",
            media_sha256="a" * 64,
            media_kind="image",
            frame_index=7,
            content_parts=(ContentPart.text_part("ignored"), ContentPart.image(b"pngbytes")),
        )
        d2 = e2.to_dict()
        self.assertNotIn("content_parts", d2)
        restored = MemoryEntry.from_dict(json.loads(json.dumps(d2)))
        self.assertEqual(restored.media_ref, "media/frame_001.png")
        self.assertEqual(restored.media_sha256, "a" * 64)
        self.assertEqual(restored.media_kind, "image")
        self.assertEqual(restored.frame_index, 7)
        self.assertEqual(restored.content_parts, ())

    def test_old_json_without_media_keys(self) -> None:
        old = {
            "schema_version": "1",
            "id": "old",
            "text": "legacy serialized memory entry",
            "topic": "",
            "valid_from": None,
            "valid_to": None,
            "source": "",
            "sensitivity": "internal",
            "supersedes": [],
            "derived_from": [],
            "extra": {},
            "status": "active",
        }
        e = MemoryEntry.from_dict(old)
        self.assertIsNone(e.media_ref)
        self.assertEqual(e.media_sha256, "")
        self.assertEqual(e.content_parts, ())


class TestLoaderMedia(unittest.TestCase):
    def _fixture(self, root: Path) -> None:
        (root / "note.md").write_text("text memory content for loader", encoding="utf-8")
        _png(root / "screen_ok.png", 800, 520, (20, 30, 40))
        _png(root / "screen_small.png", 200, 100, (50, 60, 70))
        (root / "spec.pdf").write_bytes(b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF\n")

    def test_include_media_modes_and_resolution(self) -> None:
        with TemporaryDirectory() as td:
            root = Path(td)
            self._fixture(root)

            report_false: Dict[str, int] = {}
            entries_false = load_directory_entries(root, include_media="false", report=report_false)
            self.assertEqual([e.id for e in entries_false], ["note.md"])
            self.assertEqual(report_false["media_loaded"], 0)

            text_caps = infer_model_capabilities("systemone", "strands-decider-e2b", "")
            report_text: Dict[str, int] = {}
            entries_text = load_directory_entries(
                root, include_media="auto", capabilities=text_caps, report=report_text
            )
            self.assertEqual([e.id for e in entries_text], ["note.md"])
            self.assertEqual(report_text["skipped_media"], 3)

            mm_caps = infer_model_capabilities("systemone", "gemini-decision-2", "https://example.invalid")
            report_auto: Dict[str, int] = {}
            entries_auto = load_directory_entries(
                root, include_media="auto", capabilities=mm_caps, report=report_auto
            )
            ids = {e.id for e in entries_auto}
            self.assertEqual(ids, {"note.md", "screen_ok.png", "spec.pdf"})
            self.assertEqual(report_auto["media_loaded"], 2)
            self.assertEqual(report_auto["skipped_media"], 1)
            self.assertEqual(report_auto["skipped_low_resolution"], 1)
            img_entry = next(e for e in entries_auto if e.id == "screen_ok.png")
            self.assertEqual(img_entry.media_kind, "image")
            self.assertEqual(len(img_entry.media_sha256), 64)
            self.assertEqual([p.kind for p in img_entry.content_parts], ["image"])
            pdf_entry = next(e for e in entries_auto if e.id == "spec.pdf")
            self.assertEqual(pdf_entry.media_kind, "pdf")
            self.assertEqual([p.kind for p in pdf_entry.content_parts], ["pdf"])

            report_true: Dict[str, int] = {}
            entries_true = load_directory_entries(
                root, include_media="true", capabilities=text_caps, report=report_true
            )
            self.assertEqual(report_true["media_loaded"], 2)
            self.assertEqual(report_true["skipped_low_resolution"], 1)
            self.assertEqual({e.id for e in entries_true}, {"note.md", "screen_ok.png", "spec.pdf"})

            with self.assertRaises(ValueError):
                load_directory_entries(root, include_media="invalid")


class TestCurateMedia(unittest.TestCase):
    def test_media_duplicates_and_consecutive_frame_compression(self) -> None:
        img_a = ContentPart.image(b"image-bytes-A")
        img_b = ContentPart.image(b"image-bytes-B")
        entries = [
            MemoryEntry(
                id="f0",
                text="Setting screen workspace preferences option one enabled for account.",
                topic="settings",
                valid_from="2026-12-24T10:00:00+00:00",
                media_kind="image",
                media_sha256="a" * 64,
                frame_index=0,
                content_parts=(img_a,),
            ),
            MemoryEntry(
                id="f1",
                text="Setting screen workspace preferences option one duplicated frame.",
                topic="settings",
                valid_from="2026-12-24T10:00:01+00:00",
                media_kind="image",
                media_sha256="a" * 64,
                frame_index=1,
                content_parts=(img_a,),
            ),
            MemoryEntry(
                id="f2",
                text="Setting screen workspace preferences option two enabled for account.",
                topic="settings",
                valid_from="2026-12-24T10:00:02+00:00",
                media_kind="image",
                media_sha256="b" * 64,
                frame_index=2,
                content_parts=(img_b,),
            ),
            MemoryEntry(
                id="f3",
                text="Setting screen workspace preferences option one reappears duplicated frame.",
                topic="settings",
                valid_from="2026-12-24T10:00:03+00:00",
                media_kind="image",
                media_sha256="a" * 64,
                frame_index=3,
                content_parts=(img_a,),
            ),
        ]
        caps = infer_model_capabilities("systemone", "gemini-decision-2", "")
        client = _RecordingClient(noul=0.9)
        res = curate_memory(
            client,  # type: ignore[arg-type]
            entries,
            include_media="auto",
            capabilities=caps,
            stage3_temporal_mode="metadata_only",
            curation_policy_mode="legacy_v080",
        )
        self.assertEqual(res.stats["media_mode"], "native_visual")
        self.assertEqual(res.stats["media_loaded"], 4)
        self.assertEqual(res.stats["compressed_continuous_frames"], 1)
        self.assertEqual(res.stats["media_duplicates"], 1)
        self.assertEqual(res.stats["excluded"], 2)
        # Stage 2 の decide に画像 ContentPart が伝播している
        stage2_calls = [c for c in client.calls if any(q.startswith("keep_") for q in c["questions"])]
        self.assertTrue(stage2_calls)
        self.assertTrue(any("image" in c["kinds"] for c in stage2_calls))
        decisions = {d.entry_id: d.action for d in res.manifest.decisions}
        self.assertEqual(decisions["f1"], "exclude")
        self.assertEqual(decisions["f3"], "exclude")
        self.assertEqual(decisions["f2"], "keep")
        self.assertEqual(decisions["f0"], "archive")

    def test_visual_content_parts_propagate_to_stage3_sorter(self) -> None:
        img_a = ContentPart.image(b"img-1")
        img_b = ContentPart.image(b"img-2")
        entries = [
            MemoryEntry(
                id="v0",
                text="Dashboard status panel shows order state pending approval for client account.",
                topic="dashboard",
                valid_from="2026-12-24T10:00:00+00:00",
                media_kind="image",
                media_sha256="1" * 64,
                frame_index=0,
                content_parts=(img_a,),
            ),
            MemoryEntry(
                id="v1",
                text="Dashboard status panel shows order state approved and completed for client account.",
                topic="dashboard",
                valid_from="2026-12-24T10:01:00+00:00",
                media_kind="image",
                media_sha256="2" * 64,
                frame_index=1,
                content_parts=(img_b,),
            ),
        ]
        caps = infer_model_capabilities("systemone", "gemini-decision-2", "")
        client = _RecordingClient(noul=0.85)
        res = curate_memory(
            client,  # type: ignore[arg-type]
            entries,
            include_media="auto",
            capabilities=caps,
            stage3_temporal_mode="content_only",
            curation_policy_mode="legacy_v080",
        )
        self.assertEqual(res.stats["media_mode"], "native_visual")
        comparison_calls = [c for c in client.calls if any(q.startswith("cmp") for q in c["questions"])]
        self.assertTrue(comparison_calls)
        self.assertTrue(any("image" in c["kinds"] for c in comparison_calls))

    def test_text_only_fallback_skips_media_safely(self) -> None:
        img = ContentPart.image(b"secret-image-bytes")
        entries = [
            MemoryEntry(
                id="t0",
                text="Text memory entry with visual attachment that must be skipped safely.",
                topic="topicA",
                media_kind="image",
                media_sha256="c" * 64,
                content_parts=(img,),
            )
        ]
        text_caps = infer_model_capabilities("systemone", "strands-decider-e2b", "")
        client = _RecordingClient(noul=0.9)
        res = curate_memory(
            client,  # type: ignore[arg-type]
            entries,
            include_media="auto",
            capabilities=text_caps,
            stage3_temporal_mode="metadata_only",
            curation_policy_mode="legacy_v080",
        )
        self.assertEqual(res.stats["media_mode"], "text_only_fallback")
        self.assertEqual(res.stats["skipped_media"], 1)
        self.assertEqual(res.stats["media_loaded"], 0)
        for call in client.calls:
            self.assertNotIn("image", call["kinds"])

        res_true = curate_memory(
            _RecordingClient(noul=0.9),  # type: ignore[arg-type]
            entries,
            include_media="true",
            capabilities=text_caps,
            stage3_temporal_mode="metadata_only",
            curation_policy_mode="legacy_v080",
        )
        self.assertEqual(res_true.stats["media_mode"], "text_only_fallback")
        self.assertEqual(res_true.stats["skipped_media"], 1)


class TestPurgeAndInterfaces(unittest.TestCase):
    def _build_store(self, root: Path) -> FileMemoryStore:
        store = FileMemoryStore(root)
        store.put(MemoryEntry(id="root", text="root raw screenshot memory", media_kind="image", media_sha256="d" * 64))
        store.put(MemoryEntry(id="summary", text="derived summary of root", derived_from=["root"]))
        store.put(MemoryEntry(id="fact", text="derived fact of summary", derived_from=["summary"]))
        store.put(MemoryEntry(id="other", text="unrelated memory stays intact"))
        return store

    def test_purge_dry_run_then_apply_zero_remaining(self) -> None:
        with TemporaryDirectory() as td:
            root = Path(td)
            store = self._build_store(root)
            plan = purge(store, "root", dry_run=True)
            self.assertTrue(plan["found"])
            self.assertTrue(plan["dry_run"])
            self.assertEqual(plan["deleted"], 0)
            self.assertEqual(plan["would_delete"], 3)
            self.assertEqual(sorted(plan["descendant_ids"]), ["fact", "summary"])
            self.assertEqual(plan["remaining_descendants"], 2)
            self.assertTrue(plan["irreversible"])
            self.assertIsNotNone(store.read("root"))
            self.assertIsNotNone(store.read("summary"))
            self.assertIsNotNone(store.read("fact"))

            res = purge(store, "root", dry_run=False)
            self.assertFalse(res["dry_run"])
            self.assertEqual(res["remaining_descendants"], 0)
            self.assertEqual(res["deleted"], 3)
            self.assertEqual(sorted(res["deleted_ids"]), ["fact", "root", "summary"])
            self.assertTrue(res["irreversible"])
            self.assertIn("irreversible", res["warning"].lower())
            self.assertIsNone(store.read("root"))
            self.assertIsNone(store.read("summary"))
            self.assertIsNone(store.read("fact"))
            self.assertIsNotNone(store.read("other"))
            manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
            for eid in ("root", "summary", "fact"):
                self.assertIn(eid, manifest["tombstones"])

    def test_physical_delete_cascade_result(self) -> None:
        with TemporaryDirectory() as td:
            store = self._build_store(Path(td))
            res = store.delete("summary", physical=True)
            self.assertEqual(res["deleted"], 2)
            self.assertEqual(sorted(res["affected"]), ["fact", "summary"])
            self.assertEqual(res["remaining_descendants"], 0)
            self.assertIsNone(store.read("summary"))
            self.assertIsNone(store.read("fact"))
            self.assertIsNotNone(store.read("root"))

    def test_cli_purge_dry_run_and_apply(self) -> None:
        with TemporaryDirectory() as td:
            root = Path(td)
            store = self._build_store(root)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = memory_cli_main(["purge", "--store", td, "--entry-id", "root", "--json"])
            self.assertEqual(rc, 0)
            data = json.loads(out.getvalue())
            self.assertTrue(data["dry_run"])
            self.assertIsNotNone(store.read("root"))

            out2 = io.StringIO()
            with contextlib.redirect_stdout(out2):
                rc2 = memory_cli_main(["purge", "--store", td, "--entry-id", "root", "--apply", "--json"])
            self.assertEqual(rc2, 0)
            data2 = json.loads(out2.getvalue())
            self.assertFalse(data2["dry_run"])
            self.assertEqual(data2["remaining_descendants"], 0)
            self.assertIsNone(store.read("root"))
            self.assertIsNotNone(store.read("other"))

    def test_mcp_purge_memory_and_unified_profile(self) -> None:
        with TemporaryDirectory() as td:
            root = Path(td)
            store = self._build_store(root)
            plan = execute_memory_tool("purge_memory", {"store_dir": td, "entry_id": "root"})
            self.assertTrue(plan["dry_run"])
            self.assertIsNotNone(store.read("root"))
            applied = execute_memory_tool(
                "purge_memory", {"store_dir": td, "entry_id": "root", "dry_run": False}
            )
            self.assertFalse(applied["dry_run"])
            self.assertEqual(applied["remaining_descendants"], 0)
            self.assertIsNone(store.read("fact"))

        names = {t["name"] for t in get_unified_tools_schema(["memory"])}
        self.assertIn("purge_memory", names)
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
            max_depth=3,
        )
        with TemporaryDirectory() as td:
            self._build_store(Path(td))
            out = execute_unified_tool(
                "purge_memory",
                {"store_dir": td, "entry_id": "root"},
                cfg,
                profiles=("memory",),
            )
            self.assertTrue(out["dry_run"])
            out2 = execute_unified_tool(
                "purge_memory",
                {"store_dir": td, "entry_id": "root", "dry_run": False},
                cfg,
                profiles=("memory",),
            )
            self.assertEqual(out2["remaining_descendants"], 0)

    def test_doctor_reports_memory_hygiene(self) -> None:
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
            max_depth=3,
        )
        report = build_capability_report(cfg)
        self.assertIn("memory_hygiene", report)
        self.assertTrue(report["memory_hygiene"]["purge_memory"])
        self.assertTrue(report["memory_hygiene"]["derived_from_dag_cascade"])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = sys1_main(["doctor", "--provider", "mock", "--json"])
        self.assertEqual(rc, 0)
        data = json.loads(out.getvalue())
        self.assertIn("memory_hygiene", data)
        out_text = io.StringIO()
        with contextlib.redirect_stdout(out_text):
            rc2 = sys1_main(["doctor", "--provider", "mock"])
        self.assertEqual(rc2, 0)
        text = out_text.getvalue()
        self.assertIn("Memory Hygiene", text)
        self.assertIn("purge_memory=True", text)


class _StreakNoiseClient:
    """同一観測への初回だけ逆方向を返し、2 回目以降は正答する transition 用クライアント。"""

    def __init__(self) -> None:
        self.calls = 0
        self._last_key = ""
        self._streak = 0

    def decide(self, state: Any, questions: Dict[str, Dict[str, Any]]) -> SystemOneResponse:
        self.calls += 1
        text = state_to_text(state)
        observation = text.split("Observation at Position:", 1)[1] if "Observation at Position:" in text else text
        key = observation.strip()
        if key == self._last_key:
            self._streak += 1
        else:
            self._last_key = key
            self._streak = 1
        is_post = "POST_STATE" in observation
        answers: Dict[str, Dict[str, Any]] = {}
        for qid, spec in questions.items():
            instr = str(spec.get("instructions", "")).lower()
            if "pre-transition" in instr or "has not occurred" in instr:
                truth = not is_post
            else:
                truth = is_post
            p = 0.95 if truth else 0.05
            if self._streak == 1:
                p = 1.0 - p
            answers[qid] = {"noul": p, "probability": p, "confidence": p}
        return SystemOneResponse(answers=answers, latency_ms=1.0)


class TestRobustTransitionBisect(unittest.TestCase):
    def _items(self, true_change: int = 11, n: int = 16) -> List[str]:
        return [
            f"frame_{i}: {'POST_STATE' if i >= true_change else 'PRE_STATE'}"
            for i in range(n)
        ]

    def test_reprobe_votes_1_backward_compatible(self) -> None:
        client = MockDecisionClient(
            scorer=lambda state, q: {"noul": 0.95 if "POST_STATE" in state.split("Observation at Position:", 1)[1] else 0.05}
        )
        pbs = ProbabilisticBinarySearch(
            client, error_floor=0.08, stop_confidence=0.80, max_steps=12, mode="transition"
        )
        res = pbs.search("When does it change?", self._items())
        self.assertEqual(res.best_index, 11)
        self.assertEqual(client.call_count, res.steps)

    def test_reprobe_votes_3_recovers_noisy_single_failure(self) -> None:
        single_client = _StreakNoiseClient()
        single = ProbabilisticBinarySearch(
            single_client,
            error_floor=0.08,
            stop_confidence=0.80,
            max_steps=12,
            mode="transition",
            reprobe_votes=1,
        ).search("When does it change?", self._items())
        self.assertNotEqual(single.best_index, 11)

        robust_client = _StreakNoiseClient()
        robust = ProbabilisticBinarySearch(
            robust_client,
            error_floor=0.08,
            stop_confidence=0.80,
            max_steps=12,
            mode="transition",
            reprobe_votes=3,
        ).search("When does it change?", self._items())
        self.assertEqual(robust.best_index, 11)
        self.assertGreater(robust_client.calls, single_client.calls)

    def test_symmetric_confirm_and_search_override(self) -> None:
        client = _StreakNoiseClient()
        pbs = ProbabilisticBinarySearch(
            client,
            error_floor=0.08,
            stop_confidence=0.80,
            max_steps=12,
            mode="transition",
        )
        res = pbs.search(
            "When does it change?",
            self._items(),
            reprobe_votes=3,
            symmetric_confirm=True,
        )
        self.assertEqual(res.best_index, 11)
        with self.assertRaises(ValueError):
            ProbabilisticBinarySearch(client, mode="transition", reprobe_votes=0)
        with self.assertRaises(ValueError):
            pbs.search("q", self._items(), reprobe_votes=0)


if __name__ == "__main__":
    unittest.main()
