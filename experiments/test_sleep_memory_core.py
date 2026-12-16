# -*- coding: utf-8 -*-
"""M-05: 睡眠型記憶キュレーション Layer 1 のテスト（モック完結）。"""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from memory_store_contract import FileMemoryStore, MemoryEntry  # noqa: E402
from sleep_memory_core import curate_memory  # noqa: E402
from sleep_memory_datasets import build_memory_corpus  # noqa: E402
from systemone_pathfinder.client import MockDecisionClient  # noqa: E402


class RecordingClient(MockDecisionClient):
    """decide() に渡された state を記録するモック。"""

    def __init__(self, scorer=None) -> None:
        super().__init__(scorer=scorer)
        self.states: list[str] = []

    def decide(self, state, questions):
        self.states.append(state)
        return super().decide(state, questions)


def _versions(corpus) -> dict:
    return {
        eid: int(labels["version"])
        for eid, labels in corpus.labels.items()
        if labels.get("kind") == "revision"
    }


def make_scorer(versions: dict, reject_ids: set):
    """Stage 2 は reject_ids を棄却、Stage 3 は版番号で正しく答えるスコアラー。"""

    def scorer(state: str, q_spec: dict) -> dict:
        inst = str(q_spec.get("instructions", ""))
        if "KEPT" in inst:
            m = re.search(r"Doc \d+ \((\w+)\)", inst)
            return {"probability": 0.05 if (m and m.group(1) in reject_ids) else 0.9}
        names = re.findall(r"'([^']+)'", inst)
        if len(names) >= 2:
            a, b = names[0], names[1]
            va, vb = versions.get(a, 0), versions.get(b, 0)
            if va == vb:
                return {"probability": 0.5}
            return {"probability": 0.9 if va < vb else 0.1}
        return {"probability": 0.5}

    return scorer


class TestSleepMemoryCore(unittest.TestCase):
    """Layer 1 のキュレーションをモック判定モデルで検証する。"""

    def setUp(self) -> None:
        self.corpus = build_memory_corpus(seed=42, n_topics=8, versions_per_topic=3)
        self.versions = _versions(self.corpus)
        self.confidential = {
            eid for eid, lb in self.corpus.labels.items() if lb.get("is_confidential")
        }
        self.entries = self.corpus.all_entries()

    def _run(self, stage3_client=None, mode="always"):
        client = MockDecisionClient(scorer=make_scorer(self.versions, self.confidential))
        return curate_memory(
            client,
            self.entries,
            cluster_sim_threshold=0.4,
            stage3_client=stage3_client,
            stage3_escalation_mode=mode,
            max_api_calls=600,
        )

    def test_stage0_excludes_blank_and_exact_duplicate(self) -> None:
        entries = self.entries + [MemoryEntry(id="blank1", text="   ")]
        client = MockDecisionClient(scorer=make_scorer(self.versions, self.confidential))
        res = curate_memory(client, entries, cluster_sim_threshold=0.4, max_api_calls=600)
        actions = {d.entry_id: d.action for d in res.manifest.decisions}
        self.assertEqual(actions["blank1"], "exclude")
        dup_ids = [eid for eid, lb in self.corpus.labels.items() if lb.get("kind") == "duplicate"]
        self.assertTrue(dup_ids)
        for eid in dup_ids:
            self.assertEqual(actions[eid], "exclude")

    def test_stage2_excludes_confidential(self) -> None:
        res = self._run()
        actions = {d.entry_id: d.action for d in res.manifest.decisions}
        for eid in self.confidential:
            self.assertEqual(actions.get(eid), "exclude")
        self.assertGreater(res.stats["stage2_api_calls"], 0)

    def test_stage3_archives_old_revisions(self) -> None:
        res = self._run()
        by_topic = {}
        for eid, lb in self.corpus.labels.items():
            if lb.get("kind") == "revision":
                by_topic.setdefault(lb["topic"], []).append((int(lb["version"]), eid))
        for topic, revs in by_topic.items():
            revs.sort()
            latest = revs[-1][1]
            actions = {d.entry_id: d for d in res.manifest.decisions}
            self.assertEqual(actions[latest].action, "keep", topic)
            for v, eid in revs[:-1]:
                self.assertEqual(actions[eid].action, "archive", f"{topic} v{v}")
                self.assertEqual(actions[eid].superseded_by, latest)

    def test_cloud_never_sees_confidential(self) -> None:
        cloud = RecordingClient(scorer=make_scorer(self.versions, set()))
        self._run(stage3_client=cloud, mode="always")
        joined = "\n".join(cloud.states)
        for eid in self.confidential:
            entry = next(e for e in self.entries if e.id == eid)
            self.assertNotIn(entry.text[:20], joined)
        self.assertTrue(cloud.states)  # 実際に呼ばれている

    def test_manifest_applies_to_store(self) -> None:
        res = self._run()
        with TemporaryDirectory() as td:
            store = FileMemoryStore(Path(td))
            for e in self.entries:
                store.put(e)
            summary = store.apply(res.manifest)
            self.assertGreater(summary["applied"], 0)
            active_ids = {e.id for e in store.list_entries()}
            kept = {d.entry_id for d in res.manifest.decisions if d.action == "keep"}
            self.assertEqual(active_ids, kept)

    def test_implicit_contradiction_candidates(self) -> None:
        res = self._run()
        self.assertTrue(res.implicit_contradiction_candidates)
        flat = {frozenset(p) for p in res.implicit_contradiction_candidates}
        for pair in self.corpus.implicit_contradiction_pairs:
            self.assertIn(frozenset(pair), flat)

    def test_deterministic(self) -> None:
        r1 = self._run()
        r2 = self._run()
        self.assertEqual(
            [(d.entry_id, d.action) for d in r1.manifest.decisions],
            [(d.entry_id, d.action) for d in r2.manifest.decisions],
        )

    def test_contradiction_confirmation_archives_older(self) -> None:
        base = make_scorer(self.versions, self.confidential)

        def scorer(state: str, q_spec: dict) -> dict:
            inst = str(q_spec.get("instructions", ""))
            if "not both be true" in inst or "contradict each other" in inst:
                looks_conflicting = any(w in state for w in ("大阪", "在宅", "もう触らない"))
                return {"probability": 0.9 if looks_conflicting else 0.05}
            if "more recent or supersedes" in inst:
                return {"choice": "B", "confidence": 0.9, "probabilities": {"A": 0.1, "B": 0.9}}
            return base(state, q_spec)

        client = MockDecisionClient(scorer=scorer)
        res = curate_memory(
            client, self.entries, cluster_sim_threshold=0.4, confirm_contradictions=True
        )
        self.assertGreaterEqual(res.stats["contradictions_confirmed"], 1)
        actions = {d.entry_id: d for d in res.manifest.decisions}
        for rec in res.contradiction_records:
            if not rec["confirmed"]:
                continue
            newer, older = (rec["a"], rec["b"]) if rec["newer"] == "A" else (rec["b"], rec["a"])
            older_dec = actions[older]
            self.assertEqual(older_dec.action, "archive")
            self.assertIsNotNone(older_dec.superseded_by)
            # 既に別の新しい版でアーカイブ済みなら上書きしない（最初の判断を優先）
            if older_dec.superseded_by != newer:
                self.assertIn(older_dec.superseded_by, {r["b"] if r["newer"] == "B" else r["a"] for r in res.contradiction_records})

    def test_temporal_prompt_injects_headers_only_in_stage3(self) -> None:
        entries = [
            MemoryEntry(id="m1", text="Policy: expense cap is 1000 yen for travel.", topic="expense", valid_from="2023/05/20 (Sat) 02:21"),
            MemoryEntry(id="m2", text="Policy: expense cap is 2000 yen for travel.", topic="expense", valid_from="2023/11/30 (Thu) 12:13"),
        ]
        rec_prompt = RecordingClient(scorer=lambda s, q: {"probability": 0.9})
        res_p = curate_memory(rec_prompt, entries, stage3_temporal_mode="prompt")
        self.assertEqual(res_p.stats["stage3_temporal_mode"], "prompt")
        # Stage 2 にはヘッダを付けず、Stage 3 のプロンプトにのみ付与される
        self.assertGreaterEqual(len(rec_prompt.states), 2)
        self.assertNotIn("[Recorded:", rec_prompt.states[0])
        self.assertIn("[Recorded: 2023/05/20 (Sat) 02:21 | Arrival #1]", rec_prompt.states[1])
        self.assertIn("[Recorded: 2023/11/30 (Thu) 12:13 | Arrival #2]", rec_prompt.states[1])

        rec_content = RecordingClient(scorer=lambda s, q: {"probability": 0.9})
        curate_memory(rec_content, entries, stage3_temporal_mode="content_only")
        self.assertNotIn("[Recorded:", "\n".join(rec_content.states))
        self.assertNotIn("[Arrival #", "\n".join(rec_content.states))

    def test_temporal_prompt_prior_resolves_weak_noise_but_allows_strong_content_override(self) -> None:
        # 1) 弱い誤ノイズ (p=0.40, logit=-0.405) は prior (weight=1.0) が救済して新しい m2 を残す
        entries = [
            MemoryEntry(id="m1", text="The capital of region alpha is recorded as Northport.", topic="alpha"),
            MemoryEntry(id="m2", text="The capital of region alpha is recorded as Southport.", topic="alpha"),
        ]

        def weak_wrong_scorer(state: str, q_spec: dict) -> dict:
            if "KEPT" in str(q_spec.get("instructions", "")):
                return {"probability": 0.9}
            return {"probability": 0.40}

        res_weak = curate_memory(
            MockDecisionClient(scorer=weak_wrong_scorer),
            entries,
            stage3_temporal_mode="prompt_prior",
            temporal_prior_weight=1.0,
        )
        actions_weak = {d.entry_id: d.action for d in res_weak.manifest.decisions}
        self.assertEqual(actions_weak["m2"], "keep")
        self.assertEqual(actions_weak["m1"], "archive")

        # 2) 後から到着した m2 が明示的な旧版 (p=0.05, logit=-2.94) なら内容が prior (1.0) を覆し m1 を残す
        def strong_override_scorer(state: str, q_spec: dict) -> dict:
            if "KEPT" in str(q_spec.get("instructions", "")):
                return {"probability": 0.9}
            return {"probability": 0.05}

        res_override = curate_memory(
            MockDecisionClient(scorer=strong_override_scorer),
            entries,
            stage3_temporal_mode="prompt_prior",
            temporal_prior_weight=1.0,
        )
        actions_over = {d.entry_id: d.action for d in res_override.manifest.decisions}
        self.assertEqual(actions_over["m1"], "keep")
        self.assertEqual(actions_over["m2"], "archive")

    def test_temporal_metadata_only_uses_valid_from_over_arrival_with_zero_stage3_calls(self) -> None:
        # m1 の方が valid_from が新しい（後から古い m2 がインポートされたケース）
        entries = [
            MemoryEntry(id="m1", text="Expense limit policy for business trips is 5000 yen.", topic="exp", valid_from="2023/11/30 (Thu) 12:13"),
            MemoryEntry(id="m2", text="Expense limit policy for business trips is 3000 yen.", topic="exp", valid_from="2023/08/11 (Fri) 01:11"),
        ]
        client = MockDecisionClient(scorer=lambda s, q: {"probability": 0.9})
        res = curate_memory(client, entries, stage3_temporal_mode="metadata_only")
        self.assertEqual(res.stats["stage3_local_api_calls"], 0)
        actions = {d.entry_id: d.action for d in res.manifest.decisions}
        self.assertEqual(actions["m1"], "keep")
        self.assertEqual(actions["m2"], "archive")

    def test_temporal_mode_validation(self) -> None:
        client = MockDecisionClient()
        with self.assertRaises(ValueError):
            curate_memory(client, [], stage3_temporal_mode="invalid_mode")
        with self.assertRaises(ValueError):
            curate_memory(client, [], stage3_temporal_mode="prompt_prior", temporal_prior_weight=-0.5)


if __name__ == "__main__":
    unittest.main()
