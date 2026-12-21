# -*- coding: utf-8 -*-
"""v0.9.0 条件付き睡眠記憶キュレーションのユニット＆結合テスト（オフライン・$0）。"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import systemone_gate  # noqa: E402
import systemone_memory  # noqa: E402
import systemone_pathfinder  # noqa: E402
from systemone_memory.cli import main as memory_cli_main  # noqa: E402
from systemone_memory.conditional import (  # noqa: E402
    DEFAULT_POLICY_V010,
    DEFAULT_POLICY_V090,
    _detect_archive_cycle,
    _parse_choice_probs,
    anchor_guard,
    anchor_terms,
    client_model_name,
    cluster_entries,
    compute_scoring_spec_hash,
    load_conformal_state,
    probe_pair,
)
from systemone_memory.curate import (  # noqa: E402
    curate_memory,
    curation_category_counts,
    format_memory_curation_ux,
)
from systemone_memory.mcp_server import (  # noqa: E402
    SERVER_INFO,
    TOOLS_SCHEMA,
    execute_tool as execute_memory_tool,
)
from systemone_memory.store import (  # noqa: E402
    FileMemoryStore,
    InvalidEntryError,
    ManifestDecision,
    MemoryEntry,
    MemoryManifest,
    parse_timestamp_utc,
)
from systemone_pathfinder.client import (  # noqa: E402
    MockDecisionClient,
    SystemOneResponse,
)


def _state_text(state: object) -> str:
    if isinstance(state, str):
        return state
    if isinstance(state, (list, tuple)):
        return "\n".join(
            getattr(p, "text", "") or ""
            for p in state
            if getattr(p, "kind", "") == "text"
        )
    return str(state)


class RelClient(MockDecisionClient):
    """テスト用の決定論的な System 1 クライアント。"""

    _model = "mock-rel"

    def __init__(self, behavior: str = "revision", stage2_prob: float = 0.9) -> None:
        super().__init__()
        self.behavior = behavior
        self.stage2_prob = stage2_prob
        self.states: list[str] = []

    def decide(self, state, questions):
        text_state = _state_text(state)
        self.states.append(text_state)
        answers = {}
        for qid, spec in questions.items():
            if spec.get("type") == "noul":
                answers[qid] = {"probability": self.stage2_prob, "confidence": self.stage2_prob}
                continue
            if "Memory A:" not in text_state:
                answers[qid] = {"choice": "keep", "probabilities": {"keep": 0.9}}
                continue
            a_part = text_state.split("Memory A:", 1)[1].split("Memory B:", 1)[0]
            b_part = text_state.split("Memory B:", 1)[1]
            if self.behavior == "coexist":
                probs = {
                    "A_supersedes_B": 0.02,
                    "B_supersedes_A": 0.02,
                    "coexists_conditional": 0.88,
                    "temporary_override": 0.04,
                    "unrelated_or_additive": 0.04,
                }
            else:
                a_new = ("第2版" in a_part) or ("revision 2" in a_part)
                b_new = ("第2版" in b_part) or ("revision 2" in b_part)
                if a_new and not b_new:
                    probs = {
                        "A_supersedes_B": 0.90,
                        "B_supersedes_A": 0.01,
                        "coexists_conditional": 0.03,
                        "temporary_override": 0.03,
                        "unrelated_or_additive": 0.03,
                    }
                elif b_new and not a_new:
                    probs = {
                        "A_supersedes_B": 0.01,
                        "B_supersedes_A": 0.90,
                        "coexists_conditional": 0.03,
                        "temporary_override": 0.03,
                        "unrelated_or_additive": 0.03,
                    }
                else:
                    probs = {
                        "A_supersedes_B": 0.03,
                        "B_supersedes_A": 0.03,
                        "coexists_conditional": 0.85,
                        "temporary_override": 0.03,
                        "unrelated_or_additive": 0.06,
                    }
            answers[qid] = {"choice": max(probs, key=probs.get), "probabilities": probs}
        return SystemOneResponse(answers=answers, latency_ms=1.0)


def _write_calibration(
    path: Path,
    *,
    model: str = "mock-rel",
    policy: str = DEFAULT_POLICY_V010,
    alpha: float = 0.05,
    records: list[dict] | None = None,
    hash_override: str | None = None,
) -> str:
    records = records if records is not None else (
        [{"id": f"safe{i}", "risk_score": 0.05, "still_valid": False} for i in range(29)]
        + [{"id": "unsafe1", "risk_score": 0.30, "still_valid": True}]
    )
    digest = hash_override or compute_scoring_spec_hash(
        curation_policy_mode="conditional_v010",
        policy=policy,
        decider_model=model,
        cluster_linkage="complete",
        cluster_sim_threshold=0.5,
        max_cluster_size=12,
        tau_keep_clear=0.65,
        relation_probe_symmetric=True,
        relation_probe_temporal_mode="with_metadata",
        stage2_batch_policy="topic_disjoint",
        calibration_scope="s1_single",
    )
    payload = {
        "schema_version": "2",
        "calibration_scope": "s1_single",
        "escalation_mode": "none",
        "alpha": alpha,
        "scoring_spec_hash": digest,
        "records": records,
    }
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return digest


def _revision_entries() -> list[MemoryEntry]:
    return [
        MemoryEntry(
            id="old",
            text="Project alpha policy 第1版: the travel cap is 1000 yen.",
            topic="proj",
            valid_from="2025-01-01T00:00:00Z",
        ),
        MemoryEntry(
            id="new",
            text="Project alpha policy 第2版: the travel cap is 2000 yen.",
            topic="proj",
            valid_from="2026-01-01T00:00:00Z",
        ),
    ]


class TestAnchorAndClustering(unittest.TestCase):
    def test_anchor_guard_acceptance_examples(self) -> None:
        self.assertFalse(anchor_guard("交通費の上限は 3,000 円とする。", "宿泊費の上限は 8,000 円とする。"))
        self.assertTrue(
            anchor_guard(
                "経費精算規程 第1版: 宿泊費の上限は 8,000 円とする。",
                "経費精算規程 第2版: 宿泊費の上限は 12,000 円とする。",
            )
        )
        self.assertTrue(
            anchor_guard(
                "定例ミーティングは毎週月曜日に開催する。",
                "来週だけ定例ミーティングは木曜日に変更する。",
            )
        )

    def test_anchor_terms_mask_templates_numbers_and_condition_cues(self) -> None:
        terms = anchor_terms("来週だけ定例ミーティングは 2026-12-22 に 3,000 円で変更する。")
        for cue in ("来週", "だけ", "上限", "円"):
            self.assertNotIn(cue, terms)
        self.assertTrue(any("定例" in t for t in terms))
        self.assertFalse(anchor_guard("", "何か"))
        self.assertFalse(anchor_guard("だけ", "限り"))

    def test_complete_linkage_prevents_single_link_chain(self) -> None:
        texts = [
            "anchor common alpha alpha alpha",
            "anchor common alpha alpha beta",
            "anchor common alpha beta beta",
        ]
        entries = [MemoryEntry(id=f"e{i}", text=t, topic="x") for i, t in enumerate(texts)]
        bodies = {f"e{i}": t for i, t in enumerate(texts)}
        complete = cluster_entries(
            entries, bodies, threshold=0.85, linkage="complete", max_cluster_size=12
        )
        single = cluster_entries(
            entries, bodies, threshold=0.85, linkage="legacy_single", max_cluster_size=12
        )
        self.assertEqual(single, [[0, 1, 2]])
        self.assertEqual(len(complete), 2)
        self.assertTrue(all(len(g) <= 2 for g in complete))

    def test_anchor_guard_blocks_cross_topic_trap_cluster(self) -> None:
        entries = [
            MemoryEntry(id="a", text="交通費の上限は 3,000 円とする。", topic="trip"),
            MemoryEntry(id="b", text="宿泊費の上限は 8,000 円とする。", topic="trip"),
        ]
        bodies = {e.id: e.text for e in entries}
        groups = cluster_entries(
            entries, bodies, threshold=0.10, linkage="complete", max_cluster_size=12
        )
        self.assertEqual(groups, [[0], [1]])

    def test_max_cluster_size_respected(self) -> None:
        texts = ["anchor shared alpha alpha", "anchor shared alpha beta", "anchor shared beta beta"]
        entries = [MemoryEntry(id=f"c{i}", text=t, topic="z") for i, t in enumerate(texts)]
        bodies = {f"c{i}": t for i, t in enumerate(texts)}
        for linkage in ("complete", "average"):
            groups = cluster_entries(
                entries, bodies, threshold=0.5, linkage=linkage, max_cluster_size=2
            )
            self.assertTrue(all(len(g) <= 2 for g in groups), linkage)


class TestRelationProbe(unittest.TestCase):
    def test_probe_symmetric_cancels_position_bias(self) -> None:
        class PositionClient(MockDecisionClient):
            def decide(self, state, questions):
                # 位置バイアス: 常に A 側を高く見積もる（内容非依存）
                probs = {
                    "A_supersedes_B": 0.8,
                    "B_supersedes_A": 0.1,
                    "coexists_conditional": 0.04,
                    "temporary_override": 0.03,
                    "unrelated_or_additive": 0.03,
                }
                return SystemOneResponse(answers={"relation": {"probabilities": probs}}, latency_ms=0.0)

        x = MemoryEntry(id="x", text="X_ENTRY policy old")
        y = MemoryEntry(id="y", text="Y_ENTRY policy new")
        sym = probe_pair(
            PositionClient(), x, y, 1, 2,
            symmetric=True, temporal_mode="with_metadata", media_parts_by_id={},
        )
        asym = probe_pair(
            PositionClient(), x, y, 1, 2,
            symmetric=False, temporal_mode="with_metadata", media_parts_by_id={},
        )
        self.assertAlmostEqual(sym["x_supersedes_y"], sym["y_supersedes_x"], places=6)
        self.assertAlmostEqual(sum(sym.values()), 1.0, places=6)
        self.assertNotAlmostEqual(asym["x_supersedes_y"], asym["y_supersedes_x"], places=3)

    def test_probe_temporal_headers(self) -> None:
        class Recording(MockDecisionClient):
            def __init__(self) -> None:
                super().__init__()
                self.states: list[str] = []

            def decide(self, state, questions):
                self.states.append(str(state))
                return SystemOneResponse(
                    answers={"relation": {"probabilities": {"coexists_conditional": 1.0}}},
                    latency_ms=0.0,
                )

        x = MemoryEntry(
            id="x", text="alpha policy", valid_from="2025-01-01T00:00:00Z",
            valid_to="2025-12-31T00:00:00Z", condition_scope="weekday",
        )
        y = MemoryEntry(id="y", text="beta policy")
        rec = Recording()
        probe_pair(
            rec, x, y, 3, 4, symmetric=False, temporal_mode="with_metadata", media_parts_by_id={}
        )
        state = rec.states[0]
        self.assertIn("[Recorded: 2025-01-01T00:00:00Z", state)
        self.assertIn("Valid until: 2025-12-31T00:00:00Z", state)
        self.assertIn("Scope: weekday", state)
        self.assertIn("Arrival #3", state)
        rec2 = Recording()
        probe_pair(
            rec2, x, y, 3, 4, symmetric=False, temporal_mode="content_only", media_parts_by_id={}
        )
        self.assertNotIn("[Recorded:", rec2.states[0])
        self.assertNotIn("Arrival #", rec2.states[0])

    def test_choice_probability_normalization_and_fallback(self) -> None:
        keys = ["A", "B", "C"]
        p = _parse_choice_probs({"probabilities": {"A": 1.0, "B": 0.5, "C": -0.2}}, keys)
        self.assertAlmostEqual(p["A"], 2.0 / 3.0, places=6)
        self.assertAlmostEqual(p["C"], 0.0)
        uniform = _parse_choice_probs("bad", keys)
        self.assertAlmostEqual(uniform["A"], 1.0 / 3.0)
        conf = _parse_choice_probs({"choice": "B", "confidence": 0.7}, keys)
        self.assertAlmostEqual(conf["B"], 0.7)
        self.assertAlmostEqual(conf["A"], 0.15)


class TestConformalCalibration(unittest.TestCase):
    def test_scoring_hash_sensitive_to_model_policy_and_cluster_settings(self) -> None:
        base = compute_scoring_spec_hash(decider_model="model-a", policy=DEFAULT_POLICY_V090)
        self.assertNotEqual(
            base, compute_scoring_spec_hash(decider_model="model-b", policy=DEFAULT_POLICY_V090)
        )
        self.assertNotEqual(
            base, compute_scoring_spec_hash(decider_model="model-a", policy="other policy")
        )
        self.assertNotEqual(
            base,
            compute_scoring_spec_hash(
                decider_model="model-a", policy=DEFAULT_POLICY_V090, tau_keep_clear=0.70
            ),
        )
        self.assertNotEqual(
            base,
            compute_scoring_spec_hash(
                decider_model="model-a", policy=DEFAULT_POLICY_V090, cluster_linkage="average"
            ),
        )
        self.assertEqual(client_model_name(RelClient()), "mock-rel")
        self.assertEqual(client_model_name(MockDecisionClient()), "MockDecisionClient")

    def test_calibration_loader_errors_and_l0_reasons(self) -> None:
        expected = "abc"
        with self.assertRaises(ValueError):
            load_conformal_state("no-such-file.json", alpha=0.05, expected_scoring_hash=expected)
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "cal.json"
            with self.assertRaises(ValueError):
                load_conformal_state(str(path), alpha=0.05, expected_scoring_hash=expected)
            path.write_text("{broken", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_conformal_state(str(path), alpha=0.05, expected_scoring_hash=expected)
            path.write_text(json.dumps({"schema_version": "2"}), encoding="utf-8")
            with self.assertRaises(ValueError):
                load_conformal_state(str(path), alpha=0.05, expected_scoring_hash=expected)
            path.write_text(
                json.dumps({"schema_version": "1", "alpha": 0.10, "scoring_spec_hash": expected, "records": []}),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                load_conformal_state(str(path), alpha=0.05, expected_scoring_hash=expected)
            path.write_text(
                json.dumps(
                    {
                        "schema_version": "1",
                        "alpha": 0.05,
                        "scoring_spec_hash": expected,
                        "records": [{"id": "x", "risk_score": 1.5, "still_valid": False}],
                    }
                ),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                load_conformal_state(str(path), alpha=0.05, expected_scoring_hash=expected)
            no_cal = load_conformal_state(None, alpha=0.05, expected_scoring_hash=expected)
            self.assertFalse(no_cal["calibrated"])
            self.assertEqual(no_cal["reason"], "no_calibration")
            self.assertEqual(no_cal["n_min"], 19)

    def test_calibration_loader_mismatch_insufficient_and_ok(self) -> None:
        expected = "hash-expected"
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "cal.json"
            records = [{"id": f"s{i}", "risk_score": 0.05, "still_valid": False} for i in range(29)]
            records.append({"id": "u", "risk_score": 0.30, "still_valid": True})
            payload = {
                "schema_version": "1",
                "alpha": 0.05,
                "scoring_spec_hash": "different",
                "records": records,
            }
            path.write_text(json.dumps(payload), encoding="utf-8")
            mismatch = load_conformal_state(str(path), alpha=0.05, expected_scoring_hash=expected)
            self.assertFalse(mismatch["calibrated"])
            self.assertEqual(mismatch["reason"], "scoring_spec_hash_mismatch")
            self.assertEqual(mismatch["n_cal"], 30)

            payload["scoring_spec_hash"] = expected
            payload["records"] = records[:5]
            path.write_text(json.dumps(payload), encoding="utf-8")
            insufficient = load_conformal_state(str(path), alpha=0.05, expected_scoring_hash=expected)
            self.assertFalse(insufficient["calibrated"])
            self.assertEqual(insufficient["reason"], "insufficient_calibration")
            self.assertEqual(insufficient["n_cal"], 5)

            payload["records"] = records
            path.write_text(json.dumps(payload), encoding="utf-8")
            ok = load_conformal_state(str(path), alpha=0.05, expected_scoring_hash=expected)
            self.assertTrue(ok["calibrated"])
            self.assertTrue(ok["admissible"])
            self.assertEqual(ok["reason"], "ok")
            self.assertEqual(ok["n_cal"], 30)
            self.assertLess(ok["threshold_lambda"], 0.30)
            self.assertGreater(ok["threshold_lambda"], 0.05)


class TestConditionalCuration(unittest.TestCase):
    def test_legacy_v080_reproduces_archive_and_is_labeled(self) -> None:
        entries = [
            MemoryEntry(id="old", text="Project alpha policy: the travel cap is 1000 yen.", topic="proj"),
            MemoryEntry(id="new", text="Project alpha policy: the travel cap is 2000 yen.", topic="proj"),
        ]
        res = curate_memory(
            RelClient(), entries, curation_policy_mode="legacy_v080", cluster_sim_threshold=0.4,
            max_api_calls=100,
        )
        actions = {d.entry_id: d.action for d in res.manifest.decisions}
        self.assertEqual(actions["new"], "keep")
        self.assertEqual(actions["old"], "archive")
        self.assertEqual(res.stats["curation_policy_mode"], "legacy_v080")
        self.assertFalse(res.stats["anchor_guard"])
        self.assertIn("legacy_v080", res.stats["legacy_mode_warning"])

    def test_l0_without_calibration_never_archives(self) -> None:
        res = curate_memory(RelClient(), _revision_entries(), max_api_calls=100)
        self.assertEqual(res.stats["kept"], 2)
        self.assertEqual(res.stats["archived"], 0)
        self.assertEqual(res.stats["hold_review"], 2)
        self.assertEqual(res.stats["conformal"]["reason"], "no_calibration")
        self.assertFalse(res.stats["conformal"]["calibrated"])
        self.assertEqual(res.stats["relation_probe_api_calls"], 2)
        for d in res.manifest.decisions:
            self.assertEqual(d.action, "keep")
            self.assertTrue(d.needs_review)
            self.assertEqual(d.hold_reason, "uncalibrated")
            self.assertIsNotNone(d.supersession_score)
        self.assertEqual(len(res.relation_records), 1)
        self.assertEqual(len(res.relation_records[0]["pairs"]), 1)
        self.assertEqual(res.stats["curation_policy_mode"], "conditional_v010")
        self.assertTrue(res.stats["anchor_guard"])

    def test_insufficient_and_hash_mismatch_are_l0_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "cal.json"
            _write_calibration(
                path,
                records=[{"id": f"s{i}", "risk_score": 0.05, "still_valid": False} for i in range(5)],
            )
            res = curate_memory(
                RelClient(), _revision_entries(), calibration_path=str(path), max_api_calls=100
            )
            self.assertFalse(res.stats["conformal"]["calibrated"])
            self.assertEqual(res.stats["conformal"]["reason"], "insufficient_calibration")
            self.assertEqual(res.stats["archived"], 0)
            self.assertEqual({d.hold_reason for d in res.manifest.decisions}, {"uncalibrated"})

            _write_calibration(path, hash_override="wrong-hash")
            res2 = curate_memory(
                RelClient(), _revision_entries(), calibration_path=str(path), max_api_calls=100
            )
            self.assertFalse(res2.stats["conformal"]["calibrated"])
            self.assertEqual(res2.stats["conformal"]["reason"], "scoring_spec_hash_mismatch")
            self.assertEqual(res2.stats["archived"], 0)
            self.assertEqual({d.hold_reason for d in res2.manifest.decisions}, {"calibration_invalid"})

    def test_calibrated_l1_archives_stale_keeps_winner_and_ux(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "cal.json"
            _write_calibration(path)
            res = curate_memory(
                RelClient(), _revision_entries(), calibration_path=str(path), max_api_calls=100
            )
        self.assertTrue(res.stats["conformal"]["calibrated"])
        self.assertEqual(res.stats["archived"], 1)
        self.assertEqual(res.stats["hold_review"], 0)
        self.assertEqual(res.stats["kept_latest"], 1)
        decisions = {d.entry_id: d for d in res.manifest.decisions}
        old, new = decisions["old"], decisions["new"]
        self.assertEqual(old.action, "archive")
        self.assertEqual(old.superseded_by, "new")
        self.assertEqual(old.relation, "supersedes")
        self.assertFalse(old.needs_review)
        self.assertAlmostEqual(old.supersession_score or -1, 0.1, places=4)
        self.assertEqual(new.action, "keep")
        self.assertFalse(new.needs_review)
        self.assertEqual(new.relation, "supersedes")
        self.assertEqual(res.stats["relation_counts"]["supersedes"], 2)
        cats = curation_category_counts(res.manifest.decisions)
        self.assertEqual(cats["archived"], 1)
        self.assertEqual(cats["latest_keep"], 1)
        self.assertEqual(cats["hold_review"], 0)
        ux = format_memory_curation_ux(res.manifest.decisions, res.stats)
        self.assertIn("最新版として採用: 1 件", ux)
        self.assertIn("旧版としてアーカイブ: 1 件", ux)
        self.assertNotIn("Conformal", ux)

    def test_ux_l0_explains_calibration_gap_without_jargon(self) -> None:
        res = curate_memory(RelClient(), _revision_entries(), max_api_calls=100)
        ux = format_memory_curation_ux(res.manifest.decisions, res.stats)
        self.assertIn("確認データがあと 19 件必要", ux)
        self.assertNotIn("Conformal", ux)
        self.assertNotIn("FAR", ux)

    def test_calibrated_coexist_relation_keeps_both_without_review(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "cal.json"
            _write_calibration(path)
            res = curate_memory(
                RelClient(behavior="coexist"),
                _revision_entries(),
                calibration_path=str(path),
                max_api_calls=100,
            )
        self.assertEqual(res.stats["archived"], 0)
        self.assertEqual(res.stats["hold_review"], 0)
        self.assertEqual(res.stats["conditional_keep"], 2)
        for d in res.manifest.decisions:
            self.assertEqual(d.action, "keep")
            self.assertEqual(d.relation, "coexists_conditional")
            self.assertFalse(d.needs_review)
            self.assertGreaterEqual(d.relation_probability or 0.0, 0.65)
        self.assertEqual(res.stats["relation_counts"]["coexists_conditional"], 2)
        self.assertEqual(curation_category_counts(res.manifest.decisions)["conditional_keep"], 2)

    def test_hard_guard_temporary_override_and_scope_mismatch_never_archive(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "cal.json"
            _write_calibration(path)
            default_entry = MemoryEntry(
                id="default", text="Shared policy alpha default cap is 1000 yen for travel.",
                topic="expense",
            )
            exception = MemoryEntry(
                id="summer_exception",
                text="Shared policy alpha summer exception cap is 2000 yen for travel.",
                topic="expense",
                override_of="default",
                condition_scope="summer",
                valid_from="2026-06-01T00:00:00Z",
                valid_to="2026-09-01T00:00:00Z",
                expires_at="2026-09-01T00:00:00Z",
            )
            res = curate_memory(
                RelClient(), [default_entry, exception],
                calibration_path=str(path), max_api_calls=100,
            )
            self.assertEqual(res.stats["archived"], 0)
            self.assertEqual(res.stats["relation_probe_api_calls"], 0)
            for d in res.manifest.decisions:
                self.assertEqual(d.action, "keep")
                self.assertEqual(d.relation, "temporary_override")
                self.assertFalse(d.needs_review)
            self.assertEqual(res.stats["relation_counts"]["temporary_override"], 2)

            weekday = MemoryEntry(
                id="weekday", text="Shared policy beta weekday cap is 1000 yen for travel.",
                topic="scope", condition_scope="weekday",
            )
            weekend = MemoryEntry(
                id="weekend", text="Shared policy beta weekend cap is 2000 yen for travel.",
                topic="scope", condition_scope="weekend",
            )
            res2 = curate_memory(
                RelClient(), [weekday, weekend],
                calibration_path=str(path), max_api_calls=100,
            )
            self.assertEqual(res2.stats["archived"], 0)
            self.assertEqual(res2.stats["relation_probe_api_calls"], 0)
            self.assertEqual({d.relation for d in res2.manifest.decisions}, {"coexists_conditional"})
            self.assertTrue(all(not d.needs_review for d in res2.manifest.decisions))

    def test_invalid_override_metadata_holds_for_review(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "cal.json"
            _write_calibration(path)
            default_entry = MemoryEntry(
                id="default", text="Shared policy gamma default cap is 1000 yen for travel.",
                topic="expense",
            )
            bad_exception = MemoryEntry(
                id="bad_exception",
                text="Shared policy gamma exception cap is 2000 yen for travel.",
                topic="expense",
                override_of="missing_target",
                valid_from="2026-06-01T00:00:00Z",
                valid_to="2026-09-01T00:00:00Z",
            )
            no_expiry = MemoryEntry(
                id="no_expiry",
                text="Shared policy gamma exception cap is 3000 yen for travel.",
                topic="expense",
                override_of="default",
            )
            for extra in (bad_exception, no_expiry):
                res = curate_memory(
                    RelClient(), [default_entry, extra],
                    calibration_path=str(path), max_api_calls=100,
                )
                self.assertEqual(res.stats["archived"], 0)
                self.assertEqual({d.action for d in res.manifest.decisions}, {"keep"})
                self.assertEqual(
                    {d.hold_reason for d in res.manifest.decisions}, {"invalid_metadata"}
                )
                self.assertTrue(all(d.needs_review for d in res.manifest.decisions))

    def test_budget_exhaustion_holds_cluster(self) -> None:
        res = curate_memory(RelClient(), _revision_entries(), max_api_calls=1)
        self.assertEqual(res.stats["stage2_api_calls"], 1)
        self.assertEqual(res.stats["relation_probe_api_calls"], 0)
        self.assertEqual(res.stats["archived"], 0)
        self.assertEqual({d.hold_reason for d in res.manifest.decisions}, {"api_budget_exhausted"})
        self.assertTrue(all(d.needs_review for d in res.manifest.decisions))

    def test_cycle_detection(self) -> None:
        cycles = _detect_archive_cycle({"a": "b", "b": "c", "c": "a", "d": "e", "f": "f"})
        self.assertEqual(cycles, {"a", "b", "c", "f"})

    def test_api_errors_fail_closed_to_hold_review(self) -> None:
        class RelationFailingClient(RelClient):
            def decide(self, state, questions):
                if "relation" in questions:
                    raise RuntimeError("simulated relation timeout")
                return super().decide(state, questions)

        res_rel = curate_memory(RelationFailingClient(), _revision_entries(), max_api_calls=100)
        self.assertEqual(res_rel.stats["relation_api_errors"], 1)
        self.assertEqual(res_rel.stats["archived"], 0)
        self.assertEqual(res_rel.stats["hold_review"], 2)
        self.assertEqual({d.hold_reason for d in res_rel.manifest.decisions}, {"relation_uncertain"})
        self.assertTrue(all(d.needs_review for d in res_rel.manifest.decisions))

        class Stage2FailingClient(RelClient):
            def decide(self, state, questions):
                if any(k.startswith("keep_") for k in questions):
                    raise RuntimeError("simulated Stage 2 error")
                return super().decide(state, questions)

        res_s2 = curate_memory(Stage2FailingClient(), _revision_entries(), max_api_calls=100)
        # v0.10 topic_disjoint: 同一 topic の 2 文書は別バッチで失敗するため 2 回
        self.assertEqual(res_s2.stats["stage2_api_errors"], 2)
        self.assertEqual(res_s2.stats["archived"], 0)
        self.assertEqual(res_s2.stats["hold_review"], 2)
        self.assertEqual({d.hold_reason for d in res_s2.manifest.decisions}, {"stage2_api_error"})
        self.assertTrue(all(d.needs_review for d in res_s2.manifest.decisions))

    def test_validation_errors(self) -> None:
        entries = _revision_entries()
        with self.assertRaises(ValueError):
            curate_memory(RelClient(), entries, curation_policy_mode="bad")
        with self.assertRaises(ValueError):
            curate_memory(RelClient(), entries, cluster_linkage="bad")
        with self.assertRaises(ValueError):
            curate_memory(RelClient(), entries, conformal_alpha=0.0)
        with self.assertRaises(ValueError):
            curate_memory(RelClient(), entries, tau_keep_clear=1.5)
        with self.assertRaises(ValueError):
            curate_memory(RelClient(), entries, calibration_path="missing-file.json")
        with self.assertRaises(ValueError):
            curate_memory(RelClient(), entries, relation_probe_temporal_mode="bad")


class TestStoreAsOf(unittest.TestCase):
    def test_entry_new_fields_roundtrip_and_validation(self) -> None:
        entry = MemoryEntry(
            id="e1",
            text="Summer exception policy.",
            condition_scope="summer",
            override_of="base",
            valid_to="2026-09-01T00:00:00Z",
            expires_at="2026-09-01T00:00:00+00:00",
        )
        entry.validate()
        restored = MemoryEntry.from_dict(entry.to_dict())
        self.assertEqual(restored.condition_scope, "summer")
        self.assertEqual(restored.override_of, "base")
        self.assertEqual(restored.expires_at, "2026-09-01T00:00:00+00:00")
        self.assertEqual(
            parse_timestamp_utc("2026-09-01T00:00:00Z"),
            parse_timestamp_utc("2026-09-01T00:00:00+00:00"),
        )
        with self.assertRaises(InvalidEntryError):
            MemoryEntry(id="x", text="text", override_of="x").validate()
        with self.assertRaises(InvalidEntryError):
            MemoryEntry(id="x", text="text", valid_from="not-a-date").validate()
        with self.assertRaises(InvalidEntryError):
            MemoryEntry(
                id="x", text="text", valid_to="2026-09-01T00:00:00Z",
                expires_at="2026-10-01T00:00:00Z",
            ).validate()
        MemoryEntry(id="x", text="text", valid_from="2026-09-01").validate()

    def test_as_of_view_override_window_and_missing_reference(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            store = FileMemoryStore(Path(td))
            base = MemoryEntry(
                id="base", text="Default cap is 1000 yen.", topic="expense",
                valid_from="2026-01-01T00:00:00Z",
            )
            exc = MemoryEntry(
                id="exc", text="Summer cap is 2000 yen.", topic="expense",
                override_of="base", condition_scope="summer",
                valid_from="2026-06-01T00:00:00Z",
                valid_to="2026-09-01T00:00:00Z",
                expires_at="2026-09-01T00:00:00Z",
            )
            store.put(base)
            store.put(exc)
            self.assertEqual([e.id for e in store.list_entries()], ["base", "exc"])
            self.assertEqual(
                [e.id for e in store.list_entries(as_of="2026-07-01T00:00:00Z")], ["exc"]
            )
            both = store.list_entries(as_of="2026-07-01T00:00:00Z", include_overridden=True)
            self.assertEqual({e.id for e in both}, {"base", "exc"})
            self.assertEqual(
                [e.id for e in store.list_entries(as_of="2026-09-01T00:00:00Z")], ["base"]
            )
            self.assertEqual(
                [e.id for e in store.list_entries_as_of("2026-05-31T23:59:59Z")], ["base"]
            )
            self.assertEqual(store.list_entries(as_of="2025-12-31T00:00:00Z"), [])

            dangling = MemoryEntry(
                id="dangling", text="Exception with missing target.",
                override_of="does_not_exist",
                valid_from="2026-06-01T00:00:00Z",
                valid_to="2026-09-01T00:00:00Z",
            )
            store.put(dangling)
            self.assertEqual(
                [e.id for e in store.list_entries(as_of="2026-07-01T00:00:00Z")], ["exc"]
            )

    def test_apply_preserves_decision_metadata_and_undo_restores(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            store = FileMemoryStore(Path(td))
            store.put(MemoryEntry(id="a", text="Alpha policy text."))
            manifest = MemoryManifest(
                revision=0,
                decisions=[
                    ManifestDecision(
                        "a", "keep", reason="held", relation="coexists_conditional",
                        needs_review=True, hold_reason="uncalibrated",
                        supersession_score=0.75, relation_probability=0.8,
                    )
                ],
            )
            store.apply(manifest)
            status = json.loads((Path(td) / "manifest.json").read_text(encoding="utf-8"))["status"]["a"]
            self.assertEqual(status["relation"], "coexists_conditional")
            self.assertTrue(status["needs_review"])
            self.assertEqual(status["hold_reason"], "uncalibrated")
            self.assertAlmostEqual(status["supersession_score"], 0.75)
            undo = store.undo_last_apply()
            self.assertEqual(undo["restored"], 1)
            manifest_after = json.loads(
                (Path(td) / "manifest.json").read_text(encoding="utf-8")
            )
            self.assertNotIn("a", manifest_after["status"])


class TestUxMcpCli(unittest.TestCase):
    def test_version_sync_and_mcp_schema(self) -> None:
        self.assertEqual(systemone_memory.__version__, "0.10.1")
        self.assertEqual(systemone_pathfinder.__version__, "0.10.1")
        self.assertEqual(systemone_gate.__version__, "0.10.1")
        self.assertEqual(SERVER_INFO["version"], "0.10.1")
        self.assertIn('version = "0.10.1"', (ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        tools = {t["name"]: t for t in TOOLS_SCHEMA}
        props = tools["curate_memory"]["inputSchema"]["properties"]
        for key in (
            "curation_policy_mode", "conformal_alpha", "calibration_path",
            "cluster_linkage", "relation_probe_symmetric", "escalation_mode",
            "strict_privacy", "stage2_batch_policy",
        ):
            self.assertIn(key, props)
        self.assertEqual(props["curation_policy_mode"]["default"], "conditional_v010")

    def test_mcp_curate_dryrun_apply_manifest_and_undo(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            mem = root / "memory"
            mem.mkdir()
            (mem / "old.txt").write_text(
                "Project alpha policy 第1版: the travel cap is 1000 yen.", encoding="utf-8"
            )
            (mem / "new.txt").write_text(
                "Project alpha policy 第2版: the travel cap is 2000 yen.", encoding="utf-8"
            )
            cal_path = root / "cal.json"
            store_dir = root / "store"
            _write_calibration(cal_path, model="mock-rel")
            with mock.patch("systemone_memory.mcp_server._client", return_value=RelClient()), \
                    mock.patch("systemone_memory.mcp_server._capabilities", return_value=None):
                payload = execute_memory_tool(
                    "curate_memory",
                    {
                        "directory": str(mem),
                        "store_dir": str(store_dir),
                        "calibration_path": str(cal_path),
                    },
                )
                self.assertTrue(payload["dry_run"])
                self.assertNotIn("applied", payload)
                self.assertFalse(store_dir.exists())
                self.assertEqual(payload["stats"]["curation_policy_mode"], "conditional_v010")
                self.assertIn("relation_counts", payload["stats"])
                self.assertIn("conformal", payload["stats"])
                self.assertIn("ux_categories", payload)
                self.assertIn("ux_summary", payload)
                self.assertIn("最新版として採用", payload["ux_summary"])
                dec = payload["manifest"]["decisions"][0]
                for key in (
                    "entry_id", "action", "superseded_by", "reason", "relation",
                    "needs_review", "hold_reason", "supersession_score",
                    "relation_probability",
                ):
                    self.assertIn(key, dec)
                self.assertEqual(payload["stats"]["loader_media_loaded"], 0)

                applied = execute_memory_tool(
                    "curate_memory",
                    {
                        "directory": str(mem),
                        "store_dir": str(store_dir),
                        "calibration_path": str(cal_path),
                        "dry_run": False,
                    },
                )
                self.assertFalse(applied["dry_run"])
                self.assertIn("applied", applied)
                self.assertTrue((store_dir / "manifest.json").exists())
                self.assertIn("undo_hint", applied)

                manifest_path = root / "manifest.json"
                manifest_path.write_text(json.dumps(applied, ensure_ascii=False), encoding="utf-8")
                summary = execute_memory_tool("memory_manifest", {"path": str(manifest_path)})
                self.assertIn("ux_categories", summary)
                self.assertEqual(summary["hold_review"], summary["ux_categories"]["hold_review"])
                self.assertIn("安全側で保留（要確認）", summary["ux_summary"])

                undone = execute_memory_tool("undo_memory", {"store_dir": str(store_dir)})
                self.assertGreater(undone["restored"], 0)

    def test_cli_json_human_and_legacy_modes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mem = Path(td) / "memory"
            mem.mkdir()
            (mem / "old.txt").write_text(
                "Project alpha policy 第1版: the travel cap is 1000 yen.", encoding="utf-8"
            )
            (mem / "new.txt").write_text(
                "Project alpha policy 第2版: the travel cap is 2000 yen.", encoding="utf-8"
            )
            with mock.patch("systemone_memory.cli._client", return_value=RelClient()), \
                    mock.patch("systemone_memory.cli._capabilities", return_value=None):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    code = memory_cli_main(["curate", "--dir", str(mem), "--json"])
                self.assertEqual(code, 0)
                payload = json.loads(out.getvalue())
                self.assertEqual(payload["stats"]["curation_policy_mode"], "conditional_v010")
                self.assertFalse(payload["stats"]["conformal"]["calibrated"])
                self.assertEqual(payload["stats"]["hold_review"], 2)
                self.assertTrue(payload["dry_run"])
                self.assertIn("needs_review", payload["manifest"]["decisions"][0])

                out_human = io.StringIO()
                with contextlib.redirect_stdout(out_human):
                    code2 = memory_cli_main(["curate", "--dir", str(mem)])
                self.assertEqual(code2, 0)
                human = out_human.getvalue()
                self.assertIn("最新版として採用", human)
                self.assertIn("安全側で保留（要確認）", human)

                out_legacy = io.StringIO()
                with contextlib.redirect_stdout(out_legacy):
                    code3 = memory_cli_main(
                        ["curate", "--dir", str(mem), "--policy-mode", "legacy_v080", "--json"]
                    )
                self.assertEqual(code3, 0)
                legacy_payload = json.loads(out_legacy.getvalue())
                self.assertEqual(legacy_payload["stats"]["curation_policy_mode"], "legacy_v080")
                self.assertIn("legacy_mode_warning", legacy_payload["stats"])

    def test_cli_validation_exits_nonzero_for_bad_alpha(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mem = Path(td) / "memory"
            mem.mkdir()
            (mem / "a.txt").write_text("Some sufficiently long memory text.", encoding="utf-8")
            with mock.patch("systemone_memory.cli._client", return_value=RelClient()), \
                    mock.patch("systemone_memory.cli._capabilities", return_value=None):
                with self.assertRaises(ValueError):
                    memory_cli_main(["curate", "--dir", str(mem), "--conformal-alpha", "0.0"])

    def test_conformal_safety_floor_clamps_loose_lambda(self) -> None:
        """校正値 lambda が 0.50 を超えても、既定 max_archive_risk=0.50 で置換確率 <50% の誤アーカイブを防ぐ。"""

        class WeakSupersessionClient(MockDecisionClient):
            _model = "mock-weak-sup"

            def decide(self, state, questions):
                text_state = _state_text(state)
                answers = {}
                for qid, spec in questions.items():
                    if spec.get("type") == "noul":
                        answers[qid] = {"probability": 0.95, "confidence": 0.95}
                        continue
                    a_part = text_state.split("Memory A:", 1)[1].split("Memory B:", 1)[0]
                    b_part = text_state.split("Memory B:", 1)[1]
                    b_new = "第2版" in b_part and "第2版" not in a_part
                    a_new = "第2版" in a_part and "第2版" not in b_part
                    if b_new:
                        # p_sup = 0.35 -> risk_score = 0.65 (> 0.50, <= loose lambda ~0.85)
                        probs = {
                            "A_supersedes_B": 0.05,
                            "B_supersedes_A": 0.35,
                            "coexists_conditional": 0.30,
                            "temporary_override": 0.15,
                            "unrelated_or_additive": 0.15,
                        }
                    elif a_new:
                        probs = {
                            "A_supersedes_B": 0.35,
                            "B_supersedes_A": 0.05,
                            "coexists_conditional": 0.30,
                            "temporary_override": 0.15,
                            "unrelated_or_additive": 0.15,
                        }
                    else:
                        probs = {
                            "A_supersedes_B": 0.05,
                            "B_supersedes_A": 0.05,
                            "coexists_conditional": 0.70,
                            "temporary_override": 0.10,
                            "unrelated_or_additive": 0.10,
                        }
                    answers[qid] = {"choice": max(probs, key=probs.get), "probabilities": probs}
                return SystemOneResponse(answers=answers, latency_ms=1.0)

        with tempfile.TemporaryDirectory() as td:
            cal_path = Path(td) / "loose_cal.json"
            # unsafe の最小スコアを 0.85 に置くことで raw lambda ≈ 0.85 を生成
            loose_records = (
                [{"id": f"s{i}", "risk_score": 0.10, "still_valid": False} for i in range(25)]
                + [{"id": f"u{i}", "risk_score": 0.85 + 0.01 * i, "still_valid": True} for i in range(5)]
            )
            _write_calibration(cal_path, model="mock-weak-sup", records=loose_records)
            entries = _revision_entries()

            # 既定 max_archive_risk=0.50: risk=0.65 は安全床で保留され、自動アーカイブされない
            res_clamped = curate_memory(
                WeakSupersessionClient(),
                entries,
                calibration_path=str(cal_path),
            )
            conf = res_clamped.stats["conformal"]
            self.assertTrue(conf["calibrated"])
            self.assertGreater(conf["threshold_lambda"], 0.80)
            self.assertEqual(conf["max_archive_risk"], 0.50)
            self.assertEqual(conf["effective_threshold_lambda"], 0.50)
            self.assertTrue(conf["safety_floor_clamped"])
            dec_old = next(d for d in res_clamped.manifest.decisions if d.entry_id == "old")
            self.assertEqual(dec_old.action, "keep")
            self.assertTrue(dec_old.needs_review)
            self.assertEqual(dec_old.hold_reason, "safety_floor_exceeded")

            # max_archive_risk=1.0 で安全床を明示解除すると raw lambda が効きアーカイブされる
            res_unclamped = curate_memory(
                WeakSupersessionClient(),
                entries,
                calibration_path=str(cal_path),
                max_archive_risk=1.0,
            )
            self.assertFalse(res_unclamped.stats["conformal"]["safety_floor_clamped"])
            dec_old_raw = next(d for d in res_unclamped.manifest.decisions if d.entry_id == "old")
            self.assertEqual(dec_old_raw.action, "archive")

            # 高確信 (risk=0.10 <= 0.50) は既定安全床でも正しくアーカイブされる
            cal_strong = Path(td) / "strong_cal.json"
            _write_calibration(cal_strong, model="mock-rel", records=loose_records)
            res_strong = curate_memory(
                RelClient(),
                entries,
                calibration_path=str(cal_strong),
            )
            dec_strong = next(d for d in res_strong.manifest.decisions if d.entry_id == "old")
            self.assertEqual(dec_strong.action, "archive")

            # 不正な max_archive_risk は ValueError
            for bad in (-0.1, 1.1, float("nan")):
                with self.assertRaises(ValueError):
                    curate_memory(RelClient(), entries, max_archive_risk=bad)


if __name__ == "__main__":
    unittest.main()
