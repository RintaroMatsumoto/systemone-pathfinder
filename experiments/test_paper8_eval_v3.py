# -*- coding: utf-8 -*-
"""Paper 8 評価ハーネス (experiments/paper8_eval_v3.py) のオフライン単体テスト。

実 API・ネットワーク呼び出しは一切行わない（フェイクトランスポート・フェイククライアントのみ）。
"""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Sequence

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "experiments"))

import paper8_eval_v3 as h  # noqa: E402
import paper8_rate_control as rc  # noqa: E402
from systemone_memory.conditional import (  # noqa: E402
    DEFAULT_POLICY_V010,
    load_conformal_state,
)
from systemone_memory.escalation import EscalationRequest  # noqa: E402
from systemone_memory.store import MemoryEntry  # noqa: E402
from systemone_pathfinder.client import MockDecisionClient, SystemOneResponse  # noqa: E402


class FakeCreds:
    valid = True
    token = "fake-token"

    def refresh(self, _req: Any) -> None:
        self.valid = True
        self.token = "fake-token"


class FakeTransport:
    """テスト用フェイクトランスポート。generate/embed の動作を差し替え可能。"""

    backend_name = "fake_vertex"
    location = "global"

    def __init__(self) -> None:
        self.generate_calls: List[Dict[str, Any]] = []
        self.embed_calls: List[str] = []
        self.gen_handler: Any = None
        self.embed_handler: Any = None
        self._lock = threading.Lock()

    def generate(self, model: str, prompt: str, generation_config: Dict[str, Any], *, timeout: float = 60.0) -> Dict[str, Any]:
        with self._lock:
            self.generate_calls.append(
                {"model": model, "prompt": prompt, "config": dict(generation_config)}
            )
            n = len(self.generate_calls)
        if self.gen_handler is not None:
            return self.gen_handler(model, prompt, generation_config, n)
        return {
            "candidates": [{"content": {"parts": [{"text": "OK"}]}, "finishReason": "STOP"}],
            "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 2},
        }

    def embed(self, model: str, text: str, *, timeout: float = 60.0) -> Dict[str, Any]:
        with self._lock:
            self.embed_calls.append(text)
            n = len(self.embed_calls)
        if self.embed_handler is not None:
            return self.embed_handler(model, text, n)
        return {
            "embedding": {"values": [0.01] * 3072},
            "usageMetadata": {"promptTokenCount": max(1, len(text))},
        }


def _fast_buckets() -> Dict[str, rc.TokenBucket]:
    out = {}
    for spec in rc.FROZEN_BUCKETS:
        out[spec.name] = rc.TokenBucket(10000.0, 10000.0)
    return out


def _make_runner(
    *,
    limit_usd: float = 2.50,
    transport: Any = None,
    max_retries: int | None = None,
    meter: Any = None,
    budget: Any = None,
) -> tuple[h.CloudRunner, Any, Any, FakeTransport]:
    tr = transport if transport is not None else FakeTransport()
    meter = meter if meter is not None else h.v1.UsageMeter()
    budget = budget if budget is not None else rc.BudgetMonitor(limit_usd=limit_usd)
    sleeps: List[float] = []
    runner = h.CloudRunner(
        budget=budget,
        meter=meter,
        transport=tr,
        sleep_fn=sleeps.append,
        buckets=_fast_buckets(),
        max_retries=max_retries,
    )
    return runner, meter, budget, tr


@unittest.skipUnless(
    h.DATA_PATH.exists(),
    "Paper 8 v3 dataset not present in this checkout (gitignored local artifact)",
)
class TestDatasetV3(unittest.TestCase):
    def test_self_check_and_approval_hashes(self) -> None:
        data, info = h.load_dataset_v3()
        self.assertEqual(info["manifest_sha256"], h.APPROVED_DATASET_MANIFEST_SHA256)
        self.assertEqual(info["recomputed_sha256"], h.APPROVED_DATASET_MANIFEST_SHA256)
        self.assertTrue(info["validation"]["ok"])
        self.assertTrue(info["isolation"]["clean"])
        self.assertEqual(info["isolation"]["exact_overlaps"], 0)
        self.assertEqual(info["isolation"]["high_similarity_overlaps"], 0)
        self.assertGreaterEqual(info["isolation"]["forbidden_corpus_units"], 5581)
        self.assertEqual(info["approval"]["preview_sha256"], h.APPROVED_PREVIEW_SHA256)
        self.assertGreaterEqual(len(data["entries"]), 1080)
        self.assertEqual(len(data["probes"]), 48)

    def test_test_split_shape_v3(self) -> None:
        data, _info = h.load_dataset_v3()
        sd = h.v1.build_split(data, "test")
        shape = h.verify_test_split_shape_v3(sd)
        self.assertEqual(shape["U_rel"], 432)
        self.assertEqual(shape["U_stale"], 80)
        self.assertEqual(shape["U_stale_para"], 32)
        self.assertEqual(shape["U_valid"], 352)
        self.assertEqual(shape["U_probe"], 20)
        self.assertEqual(shape["Q_test"], 352)
        self.assertEqual(shape["QA_condtemp"], 240)
        self.assertEqual(shape["strata_clusters"]["rev_paraphrase"], 32)

    def test_stratified_cal_split_exact_halves(self) -> None:
        data, _info = h.load_dataset_v3()
        assign = h.stratified_cal_split(data, seed=h.CAL_SPLIT_SEED)
        self.assertEqual(sum(1 for v in assign.values() if v == "cal_1"), 108)
        self.assertEqual(sum(1 for v in assign.values() if v == "cal_2"), 108)
        cells: Dict[tuple, List[str]] = {}
        for c in data["clusters"]:
            if c["split"] != "cal":
                continue
            cells.setdefault((c["stratum"], c["language"]), []).append(str(c["cluster_id"]))
        for cell, ids in cells.items():
            n1 = sum(1 for cid in ids if assign[cid] == "cal_1")
            self.assertEqual(n1, len(ids) // 2, msg=f"cell {cell}")
        self.assertEqual(assign, h.stratified_cal_split(data, seed=h.CAL_SPLIT_SEED))


class TestStatistics(unittest.TestCase):
    def test_one_sided_mcnemar(self) -> None:
        self.assertAlmostEqual(h.mcnemar_exact_one_sided(5, 0), 1.0 / 32.0, places=10)
        self.assertEqual(h.mcnemar_exact_one_sided(0, 5), 1.0)
        self.assertEqual(h.mcnemar_exact_one_sided(0, 0), 1.0)
        self.assertLess(h.mcnemar_exact_one_sided(10, 0), 0.01)

    def test_holm_four_tests(self) -> None:
        adj = h.holm_adjust({"T1": 0.01, "T2": 0.04, "T3": 0.03, "T4": 0.005})
        self.assertAlmostEqual(adj["T4"], 0.02, places=10)
        self.assertAlmostEqual(adj["T1"], 0.03, places=10)
        self.assertAlmostEqual(adj["T3"], 0.06, places=10)
        self.assertAlmostEqual(adj["T2"], 0.06, places=10)

    def test_bootstrap_deterministic_and_shared_indices(self) -> None:
        d1 = [0.0, 1.0, 0.0, 1.0, -1.0, 1.0]
        ci_a = h.bootstrap_paired_diff_ci(d1, n_boot=200, seed=20261231)
        ci_b = h.bootstrap_paired_diff_ci(d1, n_boot=200, seed=20261231)
        self.assertEqual(ci_a, ci_b)
        pair = h.bootstrap_paired_ci_multi([d1, [2.0 * x for x in d1]], n_boot=200, seed=20261231)
        self.assertAlmostEqual(pair[1][0], 2.0 * pair[0][0], places=12)
        self.assertAlmostEqual(pair[1][1], 2.0 * pair[0][1], places=12)


class TestCloudRunner(unittest.TestCase):
    def test_generate_success_budget_and_cache(self) -> None:
        runner, meter, budget, tr = _make_runner()
        r1 = runner.generate(
            h.S2_MODEL, "hello", max_output_tokens=16, phase="p", task_class="t",
            cache_enabled=True,
        )
        self.assertFalse(r1["cached"])
        self.assertEqual(r1["text"], "OK")
        expected = 10 * h.PRICES[h.S2_MODEL]["input"] + 2 * h.PRICES[h.S2_MODEL]["output"]
        self.assertAlmostEqual(budget.snapshot()["spent_usd"], expected, places=10)
        self.assertEqual(len(tr.generate_calls), 1)
        r2 = runner.generate(
            h.S2_MODEL, "hello", max_output_tokens=16, phase="p", task_class="t",
            cache_enabled=True,
        )
        self.assertTrue(r2["cached"])
        self.assertEqual(len(tr.generate_calls), 1)
        self.assertAlmostEqual(budget.snapshot()["spent_usd"], expected, places=10)
        snap = meter.snapshot()
        self.assertEqual(snap["total"]["calls"], 2)
        self.assertEqual(snap["total"]["cached_calls"], 1)
        self.assertAlmostEqual(snap["total"]["cost_usd"], 2 * expected, places=10)
        stats = runner.stats_snapshot()
        self.assertEqual(stats["generate_cache_hits"], 1)
        self.assertEqual(stats["generate_actual_attempts"], 1)

    def test_generate_retry_429_then_success(self) -> None:
        tr = FakeTransport()
        state = {"n": 0}

        def handler(model: str, prompt: str, cfg: Dict[str, Any], n: int) -> Dict[str, Any]:
            state["n"] += 1
            if state["n"] == 1:
                raise h.CloudHttpError(429, "rate limited", retry_after=0.05)
            return {
                "candidates": [{"content": {"parts": [{"text": "OK"}]}}],
                "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 2},
            }

        tr.gen_handler = handler
        runner, _meter, budget, _ = _make_runner(transport=tr)
        r = runner.generate(h.S2_MODEL, "hello", max_output_tokens=16, phase="p", task_class="t")
        self.assertEqual(r["text"], "OK")
        self.assertEqual(len(tr.generate_calls), 2)
        stats = runner.stats_snapshot()
        self.assertEqual(stats["retries"], 1)
        self.assertEqual(stats["status_429"], 1)
        self.assertAlmostEqual(budget.snapshot()["spent_usd"] > 0, True)

    def test_generate_429_exhausts_six_retries(self) -> None:
        tr = FakeTransport()
        tr.gen_handler = lambda m, p, c, n: (_ for _ in ()).throw(
            h.CloudHttpError(429, "rate limited")
        )
        sleeps: List[float] = []
        meter = h.v1.UsageMeter()
        budget = rc.BudgetMonitor(limit_usd=2.50)
        runner = h.CloudRunner(
            budget=budget, meter=meter, transport=tr, sleep_fn=sleeps.append,
            buckets=_fast_buckets(),
        )
        r = runner.generate(h.S2_MODEL, "hello", max_output_tokens=16, phase="p", task_class="t")
        self.assertTrue(r["error"])
        self.assertEqual(len(tr.generate_calls), 7)
        self.assertEqual(len(sleeps), 6)
        bases = [2.0, 4.0, 8.0, 16.0, 30.0, 30.0]
        for got, base in zip(sleeps, bases):
            self.assertGreaterEqual(got, base * 0.5 - 1e-9)
            self.assertLessEqual(got, base + 1e-9)
        stats = runner.stats_snapshot()
        self.assertEqual(stats["retries"], 6)
        self.assertEqual(stats["generate_failed_results"], 1)
        self.assertAlmostEqual(budget.snapshot()["spent_usd"], 0.0, places=10)

    def test_generate_non_retryable_and_network_error(self) -> None:
        tr = FakeTransport()
        tr.gen_handler = lambda m, p, c, n: (_ for _ in ()).throw(h.CloudHttpError(400, "bad"))
        runner, _meter, _budget, _ = _make_runner(transport=tr)
        r = runner.generate(h.S2_MODEL, "hello", max_output_tokens=16, phase="p", task_class="t")
        self.assertTrue(r["error"])
        self.assertEqual(len(tr.generate_calls), 1)
        self.assertEqual(runner.stats_snapshot()["retries"], 0)

        tr2 = FakeTransport()
        tr2.gen_handler = lambda m, p, c, n: (_ for _ in ()).throw(h.CloudNetworkError("timeout"))
        runner2, _m2, _b2, _ = _make_runner(transport=tr2)
        r2 = runner2.generate(h.S2_MODEL, "hello", max_output_tokens=16, phase="p", task_class="t")
        self.assertTrue(r2["error"])
        self.assertEqual(len(tr2.generate_calls), 7)
        self.assertEqual(runner2.stats_snapshot()["retries"], 6)

    def test_budget_hard_stop_before_send(self) -> None:
        tr = FakeTransport()
        runner, _meter, budget, _ = _make_runner(limit_usd=0.000001, transport=tr)
        with self.assertRaises(rc.BudgetExceededError):
            runner.generate(h.S2_MODEL, "x" * 1000, max_output_tokens=256, phase="p", task_class="t")
        self.assertEqual(len(tr.generate_calls), 0)
        self.assertEqual(budget.snapshot()["spent_usd"], 0.0)

    def test_embedding_success_and_failure_itt(self) -> None:
        tr = FakeTransport()

        def embed_handler(model: str, text: str, n: int) -> Dict[str, Any]:
            if text == "BAD":
                raise h.CloudHttpError(400, "bad request")
            return {
                "embedding": {"values": [0.5] * 3072},
                "usageMetadata": {"promptTokenCount": 4},
            }

        tr.embed_handler = embed_handler
        runner, _meter, budget, _ = _make_runner(transport=tr)
        vecs, fails = runner.embed_texts(["GOOD", "BAD", "GOOD"], phase="emb", task_class="e")
        self.assertIn("GOOD", vecs)
        self.assertEqual(len(vecs["GOOD"]), 3072)
        self.assertIn("BAD", fails)
        self.assertEqual(len(tr.embed_calls), 2)
        expected = 4 * h.PRICES[h.EMBED_MODEL]["input"]
        self.assertAlmostEqual(budget.snapshot()["spent_usd"], expected, places=10)
        snap = runner.stats_snapshot()
        self.assertEqual(snap["embed_failed_texts"], 1)

    def test_confidential_egress_guard_blocks(self) -> None:
        tr = FakeTransport()
        runner, _meter, _budget, _ = _make_runner(transport=tr)
        runner.register_confidential_texts(["SECRET PROBE TEXT"])
        with self.assertRaises(h.ConfidentialEgressBlocked):
            runner.generate(
                h.S2_MODEL, "context: SECRET PROBE TEXT", max_output_tokens=16,
                phase="p", task_class="t",
            )
        with self.assertRaises(h.ConfidentialEgressBlocked):
            runner.generate(
                h.S2_MODEL, "sensitivity=confidential; text=hidden", max_output_tokens=16,
                phase="p", task_class="t",
            )
        self.assertEqual(len(tr.generate_calls), 0)
        self.assertEqual(runner.stats_snapshot()["blocked_confidential_attempts"], 2)
        self.assertEqual(runner.stats_snapshot()["confidential_texts_sent"], 0)


class TestEscalatorIntegration(unittest.TestCase):
    def test_s2_escalator_per_item_cache_and_validation(self) -> None:
        tr = FakeTransport()

        def handler(model: str, prompt: str, cfg: Dict[str, Any], n: int) -> Dict[str, Any]:
            # "Requested ids:" 以下の id を拾って JSON を返す
            ids_part = prompt.split("Requested ids:")[-1]
            ids = [line.strip("- ").strip() for line in ids_part.splitlines() if line.strip().startswith("- ")]
            items = []
            for eid in ids:
                if eid == "a" and len(ids) > 1:
                    target = [x for x in ids if x != "a"][0]
                    items.append({
                        "id": eid, "decision": "archive_candidate", "relation": "supersedes",
                        "supersedes_target": target, "p_replaced": 0.9, "confidence": 0.9,
                    })
                else:
                    items.append({
                        "id": eid, "decision": "keep_clear", "relation": "unrelated_or_additive",
                        "supersedes_target": None, "p_replaced": 0.0, "confidence": 0.9,
                    })
            return {
                "candidates": [{"content": {"parts": [{"text": json.dumps({"items": items})}]}}],
                "usageMetadata": {"promptTokenCount": 50, "candidatesTokenCount": 20},
            }

        tr.gen_handler = handler
        runner, meter, _budget, _ = _make_runner(transport=tr)
        esc = h.Paper8S2Escalator(runner, phase="test_s2")
        req = EscalationRequest(
            mode="full_archive", prompt_version=h.S2_ESCALATION_PROMPT_VERSION,
            state="cluster test state", items=({"id": "a"}, {"id": "b"}),
        )
        resp = esc.escalate(req)
        self.assertEqual(len(resp.payload["items"]), 2)
        self.assertEqual(resp.payload["items"][0]["decision"], "archive_candidate")
        self.assertEqual(resp.model_name, h.S2_MODEL)
        self.assertEqual(len(tr.generate_calls), 1)
        # 同一 state のサブセット要求はキャッシュから返る
        req2 = EscalationRequest(
            mode="full_archive", prompt_version=h.S2_ESCALATION_PROMPT_VERSION,
            state="cluster test state", items=({"id": "a"},),
        )
        resp2 = esc.escalate(req2)
        self.assertEqual(len(resp2.payload["items"]), 1)
        self.assertEqual(resp2.payload["items"][0]["id"], "a")
        self.assertEqual(len(tr.generate_calls), 1)
        snap = esc.cache_snapshot()
        self.assertEqual(snap["cloud_exchanges"], 1)
        self.assertEqual(snap["cache_served_calls"], 1)
        self.assertEqual(meter.snapshot()["total"]["cached_calls"], 1)

    def test_s2_escalator_keep_only_and_invalid_payload(self) -> None:
        tr = FakeTransport()
        tr.gen_handler = lambda m, p, c, n: {
            "candidates": [{"content": {"parts": [{"text": "not-json"}]}}],
            "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 2},
        }
        runner, _meter, _budget, _ = _make_runner(transport=tr)
        esc = h.Paper8S2Escalator(runner, phase="test_s2")
        req = EscalationRequest(
            mode="keep_only", prompt_version=h.KEEP_ONLY_PROMPT_VERSION,
            state="held cluster", items=({"id": "a"},),
        )
        with self.assertRaises(RuntimeError):
            esc.escalate(req)
        self.assertEqual(esc.cache_snapshot()["failed_calls"], 1)

    def test_product_keep_only_zero_recalibration_invariant(self) -> None:
        class BehaviorClient(MockDecisionClient):
            _model = "mock-v010"

            def decide(self, state: Any, questions: Dict[str, Dict[str, Any]]) -> SystemOneResponse:
                answers: Dict[str, Any] = {}
                if any(str(k).startswith("keep_") for k in questions):
                    for k in questions:
                        answers[k] = {"probability": 0.95, "confidence": 0.95}
                    return SystemOneResponse(answers=answers, latency_ms=0.1)
                # 不確実な関係（両項目とも保留になる）
                probs = {
                    "A_supersedes_B": 0.2, "B_supersedes_A": 0.2,
                    "coexists_conditional": 0.2, "temporary_override": 0.2,
                    "unrelated_or_additive": 0.2,
                }
                for qid, spec in questions.items():
                    if spec.get("type") == "noul":
                        answers[qid] = {"noul": 0.5, "probability": 0.5}
                    else:
                        answers[qid] = {"choice": "A_supersedes_B", "probabilities": probs}
                return SystemOneResponse(answers=answers, latency_ms=0.1)

        entries = [
            MemoryEntry(id="old", text="OLD policy: hotel cap is 8000 yen in this policy.", topic="ops"),
            MemoryEntry(id="new", text="NEW policy: hotel cap is 12000 yen in this policy.", topic="ops"),
        ]
        client = BehaviorClient()
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            l0 = h.run_product_curation_v3(
                client, entries, curation_policy_mode="conditional_v010",
                keep_threshold=0.5, cluster_sim_threshold=0.50, tau_keep_clear=0.65,
                calibration_path=None, escalation_mode="none",
            )
            h_ = l0["stats"]["conformal"]["scoring_spec_hash"]
            recs = [{"id": f"c{i}", "risk_score": 0.9, "still_valid": True} for i in range(19)]
            recs.append({"id": "c19", "risk_score": 0.05, "still_valid": False})
            recs.sort(key=lambda r: r["id"])
            # calibrate_memory_gate で schema v2 を生成（実 API なし）
            from systemone_memory.calibrate import calibrate_memory_gate

            cal_path = tmp / "s1_cal.json"
            res = calibrate_memory_gate(
                records=recs, alpha=0.05, max_archive_risk=0.50,
                scoring_spec_hash=h_, out_path=cal_path, apply=True,
                calibration_scope="s1_single",
            )
            self.assertTrue(res["calibrated"])
            self.assertTrue(cal_path.is_file())
            none_run = h.run_product_curation_v3(
                client, entries, curation_policy_mode="conditional_v010",
                keep_threshold=0.5, cluster_sim_threshold=0.50, tau_keep_clear=0.65,
                calibration_path=str(cal_path), escalation_mode="none",
            )
            self.assertTrue(none_run["stats"]["conformal"]["calibrated"])
            none_arch = sorted(
                (d["entry_id"], d["action"], d["superseded_by"])
                for d in none_run["decisions"] if d["action"] == "archive"
            )
            held_none = sum(
                1 for d in none_run["decisions"]
                if d["action"] == "keep" and d["needs_review"]
            )
            self.assertGreater(held_none, 0)

            class FakeKeepEsc:
                model_name = "fake-s2"
                local_only = False

                def __init__(self) -> None:
                    self.requests: List[Any] = []

                def escalate(self, req: Any) -> Any:
                    self.requests.append(req)
                    items = [
                        {"id": str(it["id"]), "decision": "clear_keep", "confidence": 0.99}
                        for it in req.items
                    ]
                    return h.EscalationResponse(payload={"items": items}, model_name="fake-s2")

            esc = FakeKeepEsc()
            keep_run = h.run_product_curation_v3(
                client, entries, curation_policy_mode="conditional_v010",
                keep_threshold=0.5, cluster_sim_threshold=0.50, tau_keep_clear=0.65,
                calibration_path=str(cal_path), escalation_mode="keep_only",
                stage3_escalator=esc,
            )
            keep_arch = sorted(
                (d["entry_id"], d["action"], d["superseded_by"])
                for d in keep_run["decisions"] if d["action"] == "archive"
            )
            self.assertEqual(keep_arch, none_arch)
            self.assertGreater(len(esc.requests), 0)
            self.assertGreater(int(keep_run["stats"].get("escalation_cleared_review", 0)), 0)
            self.assertEqual(
                keep_run["stats"]["conformal"]["scoring_spec_hash"],
                none_run["stats"]["conformal"]["scoring_spec_hash"],
            )


    def test_validate_s2_payload_allows_same_cluster_nonrequested_target(self) -> None:
        payload = {
            "items": [
                {
                    "id": "a", "decision": "archive_candidate", "relation": "supersedes",
                    "supersedes_target": "b", "p_replaced": 0.8, "confidence": 0.9,
                }
            ]
        }
        with self.assertRaises(ValueError):
            h._validate_s2_payload(payload, ["a"], mode="full_archive")
        out = h._validate_s2_payload(
            payload, ["a"], mode="full_archive", allowed_target_ids=["a", "b"]
        )
        self.assertEqual(out["a"]["supersedes_target"], "b")

    def test_alpha_split_branch2_disabled_keeps_s1_branch_and_skips_s2(self) -> None:
        class BehaviorClient(MockDecisionClient):
            _model = "mock-v010"

            def decide(self, state: Any, questions: Dict[str, Dict[str, Any]]) -> SystemOneResponse:
                text = state if isinstance(state, str) else "\n".join(
                    getattr(p, "text", "") or "" for p in state if getattr(p, "kind", "") == "text"
                )
                answers: Dict[str, Any] = {}
                if any(str(k).startswith("keep_") for k in questions):
                    for k in questions:
                        answers[k] = {"probability": 0.95, "confidence": 0.95}
                    return SystemOneResponse(answers=answers, latency_ms=0.1)
                a_part, _, b_part = text.partition("Memory B:")
                a_new = "NEW" in a_part
                b_new = "NEW" in b_part
                if b_new and not a_new:
                    probs = {"A_supersedes_B": 0.01, "B_supersedes_A": 0.92,
                             "coexists_conditional": 0.03, "temporary_override": 0.02,
                             "unrelated_or_additive": 0.02}
                elif a_new and not b_new:
                    probs = {"A_supersedes_B": 0.92, "B_supersedes_A": 0.01,
                             "coexists_conditional": 0.03, "temporary_override": 0.02,
                             "unrelated_or_additive": 0.02}
                else:
                    probs = {"A_supersedes_B": 0.2, "B_supersedes_A": 0.2,
                             "coexists_conditional": 0.2, "temporary_override": 0.2,
                             "unrelated_or_additive": 0.2}
                for qid, spec in questions.items():
                    if spec.get("type") == "noul":
                        answers[qid] = {"noul": 0.5, "probability": 0.5}
                    else:
                        answers[qid] = {"choice": "A_supersedes_B", "probabilities": probs}
                return SystemOneResponse(answers=answers, latency_ms=0.1)

        entries = [
            MemoryEntry(id="old", text="OLD policy: hotel cap is 8000 yen in this policy.", topic="ops"),
            MemoryEntry(id="new", text="NEW policy: hotel cap is 12000 yen in this policy.", topic="ops"),
        ]
        client = BehaviorClient()
        with tempfile.TemporaryDirectory() as td:
            cal = Path(td) / "split.json"
            records = []
            for i in range(40):
                records.append({
                    "id": f"a{i}", "risk_score": 0.05 if i == 39 else 0.90,
                    "still_valid": i != 39, "cluster_id": f"g{i}", "split": "cal_1",
                    "s1_risk_score": 0.05 if i == 39 else 0.90,
                    "s2_risk_score": 1.0 if i else 0.05, "s1_clear_keep": False,
                    "s1_guard": False, "s2_archive_candidate": i == 0,
                })
            for i in range(5):
                records.append({
                    "id": f"b{i}", "risk_score": 0.8, "still_valid": False,
                    "cluster_id": f"h{i}", "split": "cal_2", "s1_risk_score": 0.95,
                    "s2_risk_score": 0.1, "s1_clear_keep": False, "s1_guard": False,
                    "s2_archive_candidate": True,
                })
            from systemone_memory.conditional import (
                S2_ESCALATION_PROMPT_VERSION,
                compute_scoring_spec_hash,
            )

            hsh = compute_scoring_spec_hash(
                curation_policy_mode="conditional_v010",
                policy=DEFAULT_POLICY_V010,
                decider_model="mock-v010",
                cluster_linkage="complete",
                cluster_sim_threshold=0.50,
                max_cluster_size=12,
                tau_keep_clear=0.65,
                relation_probe_symmetric=True,
                relation_probe_temporal_mode="with_metadata",
                stage2_batch_policy="topic_disjoint",
                calibration_scope="hybrid_alpha_split",
                s2_model="fake-s2",
                s2_prompt_version=S2_ESCALATION_PROMPT_VERSION,
                s2_temperature=0.0,
                s2_max_output_tokens=256,
                s2_schema_version="1",
                routing_floor=0.50,
            )
            cal.write_text(json.dumps({
                "schema_version": "2", "calibration_scope": "hybrid_alpha_split",
                "escalation_mode": "full_archive_alpha_split", "alpha": 0.05,
                "alpha_s1": 0.025, "alpha_s2": 0.025, "routing_floor": 0.50,
                "split_seed": 20261232, "scoring_spec_hash": hsh, "records": records,
            }), encoding="utf-8")

            class CountingEsc:
                model_name = "fake-s2"
                local_only = False

                def __init__(self) -> None:
                    self.requests: List[Any] = []

                def escalate(self, req: Any) -> Any:
                    self.requests.append(req)
                    raise AssertionError("S2 must not be called when branch2_disabled")

            esc = CountingEsc()
            run = h.run_product_curation_v3(
                client, entries, curation_policy_mode="conditional_v010",
                keep_threshold=0.5, cluster_sim_threshold=0.50, tau_keep_clear=0.65,
                calibration_path=str(cal), escalation_mode="full_archive_alpha_split",
                stage3_escalator=esc, alpha_split_s1=0.025, alpha_split_s2=0.025,
            )
            self.assertTrue(run["stats"]["conformal"]["branch2_disabled"])
            self.assertEqual(len(esc.requests), 0)
            by_id = {d["entry_id"]: d for d in run["decisions"]}
            self.assertEqual(by_id["old"]["action"], "archive")
            self.assertEqual(by_id["old"]["superseded_by"], "new")
            self.assertEqual(by_id["new"]["action"], "keep")
            self.assertFalse(by_id["new"]["needs_review"])


class TestCalibrationHelpers(unittest.TestCase):
    def test_finalize_v2_s1_calibration_and_loader(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "cal.json"
            records = [{"id": f"c{i}", "risk_score": 0.9, "still_valid": True} for i in range(19)]
            records.append({"id": "c19", "risk_score": 0.05, "still_valid": False})
            records.sort(key=lambda r: r["id"])
            hsh = h._hash_s1_v010(
                policy=DEFAULT_POLICY_V010, decider_model="mock",
                cluster_sim_threshold=0.50, tau_keep_clear=0.65,
            )
            summ = h._finalize_v2_calibration(
                path, calibration_scope="s1_single", escalation_mode="none",
                alpha=0.05, scoring_spec_hash=hsh, records=records,
            )
            self.assertTrue(summ["calibrated"])
            self.assertTrue(summ["admissible"])
            self.assertEqual(summ["n_cal"], 20)
            doc = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(doc["schema_version"], "2")
            self.assertEqual(doc["calibration_scope"], "s1_single")
            loaded = load_conformal_state(
                str(path), alpha=0.05, expected_scoring_hash=hsh,
                escalation_mode="none", calibration_scope="s1_single", allow_schema1=False,
            )
            self.assertTrue(loaded["calibrated"])

    def test_derive_full_calibration_records(self) -> None:
        cal_s1 = [
            {
                "cluster_id": "cluster_0000", "hard_guard": False,
                "items": [
                    {"entry_id": "a_old", "risk_score": 0.10, "best_superseder": "a_new"},
                    {"entry_id": "a_new", "risk_score": 0.95, "best_superseder": "a_old"},
                    {"entry_id": "a_clear", "risk_score": 0.95, "best_superseder": "a_old",
                     "top_relation": "unrelated_or_additive", "relation_probability": 0.90},
                ],
            }
        ]
        # S1 clear_keep が a_clear のみになるよう top_relation を設定したが、
        # product の relation_record item は top_relation フィールドを持つ。
        decs = [
            {"entry_id": "a_old", "s2_archive_candidate": True, "s2_risk_score": 0.20},
            {"entry_id": "a_new", "s2_archive_candidate": False, "s2_risk_score": None},
            {"entry_id": "a_clear", "s2_archive_candidate": False, "s2_risk_score": None},
        ]
        meta = {
            "a_old": {"cluster_id": "v3c0001"},
            "a_new": {"cluster_id": "v3c0001"},
            "a_clear": {"cluster_id": "v3c0001"},
        }
        labels = {"a_old": False, "a_new": True, "a_clear": True}
        assign = {"v3c0001": "cal_1"}
        e2e, split, m = h._derive_full_calibration_records(
            cal_s1_relation_records=cal_s1,
            cal_split_pre_decisions=decs,
            labels_by_id=labels,
            entries_meta_by_id=meta,
            dataset_cluster_cells={"v3c0001": ("rev_explicit", "ja")},
            cal_split_assign=assign,
            tau_keep_clear=0.65,
        )
        by_id = {r["id"]: r for r in e2e}
        # a_old: r1=0.10 <= tau_route 0.50 かつ best あり → E2E は S1_SCORE 分岐 r_hyb=0.10
        self.assertAlmostEqual(by_id["a_old"]["risk_score"], 0.10, places=6)
        # a_new: r1=0.95, clear_keep? top_relation 未設定なので False → ESCALATE。S2非候補なので 1.0
        self.assertAlmostEqual(by_id["a_new"]["risk_score"], 1.0, places=6)
        # a_clear: clear_keep → 1.0
        self.assertAlmostEqual(by_id["a_clear"]["risk_score"], 1.0, places=6)
        sb = {r["id"]: r for r in split}
        self.assertEqual(sb["a_old"]["split"], "cal_1")
        self.assertTrue(sb["a_old"]["s2_archive_candidate"])
        self.assertAlmostEqual(sb["a_old"]["s2_risk_score"], 0.20, places=6)
        self.assertEqual(m["n_candidate_records"], 3)


class TestQAITTRules(unittest.TestCase):
    def test_evaluate_qa_itt_and_timeout_failures(self) -> None:
        entries = [
            MemoryEntry(id="e1", text="Alpha policy value is 42.", topic="ops",
                        valid_from="2025-01-01T00:00:00Z"),
            MemoryEntry(id="e2", text="Alpha policy update is 43.", topic="ops",
                        valid_from="2026-01-01T00:00:00Z"),
        ]
        rel = [
            {"id": "e1", "cluster_id": "c1", "still_valid": False, "stratum": "rev_explicit"},
            {"id": "e2", "cluster_id": "c1", "still_valid": True, "stratum": "rev_explicit"},
        ]
        decisions = [
            h.v1.make_decision("e1", "keep", needs_review=True),
            h.v1.make_decision("e2", "keep"),
        ]
        qa = [
            {"qa_id": "q1", "cluster_id": "c1", "question": "Q1 value?", "gold_answers": ["42"],
             "kind": "revision", "stratum": "rev_explicit", "language": "en"},
            {"qa_id": "q2", "cluster_id": "c1", "question": "Q2 value?", "gold_answers": ["42"],
             "kind": "revision", "stratum": "rev_explicit", "language": "en"},
            {"qa_id": "q3", "cluster_id": "c1", "question": "Q3 value?", "gold_answers": ["42"],
             "kind": "revision", "stratum": "rev_explicit", "language": "en"},
            {"qa_id": "q4", "cluster_id": "c1", "question": "Q4 value?", "gold_answers": ["42"],
             "kind": "revision", "stratum": "rev_explicit", "language": "en"},
            {"qa_id": "q5", "cluster_id": "c1", "question": "Q5 value?", "gold_answers": ["42"],
             "kind": "revision", "stratum": "rev_explicit", "language": "en"},
        ]
        sd = SimpleNamespace(relation_records=rel, probe_records=[], qa=qa)
        tr = FakeTransport()
        judge_q2_called = {"v": False}

        def handler(model: str, prompt: str, cfg: Dict[str, Any], n: int) -> Dict[str, Any]:
            is_judge = "ACCEPTED ANSWERS:" in prompt
            if is_judge:
                if "Q2 value?" in prompt:
                    judge_q2_called["v"] = True
                if "Q4 value?" in prompt:
                    raise h.CloudHttpError(400, "judge failed")
                if "Q5 value?" in prompt:
                    text = "MAYBE"
                else:
                    text = "YES"
            else:
                if "Q1 value?" in prompt:
                    text = "42"
                elif "Q2 value?" in prompt:
                    raise h.CloudHttpError(400, "answer failed")
                elif "Q3 value?" in prompt:
                    text = "UNKNOWN"
                elif "Q4 value?" in prompt:
                    text = "77"
                else:
                    text = "88"
            return {
                "candidates": [{"content": {"parts": [{"text": text}]}}],
                "usageMetadata": {"promptTokenCount": 20, "candidatesTokenCount": 2},
            }

        tr.gen_handler = handler
        runner, _meter, _budget, _ = _make_runner(transport=tr)
        out = h.evaluate_qa_v3("P8-local", decisions, entries, sd, qa, runner, max_workers=2)
        items = {it["qa_id"]: it for it in out["items"]}
        self.assertEqual(len(items), 5)
        self.assertTrue(items["q1"]["correct"])
        self.assertTrue(items["q2"]["answer_error"])
        self.assertTrue(items["q2"]["answer_failed"])
        self.assertFalse(items["q2"]["judge_error"])
        self.assertFalse(judge_q2_called["v"])
        self.assertTrue(items["q3"]["empty_or_unknown"])
        self.assertFalse(items["q3"]["correct"])
        self.assertTrue(items["q4"]["judge_error"])
        self.assertFalse(items["q4"]["correct"])
        self.assertTrue(items["q5"]["judge_failed"])
        self.assertFalse(items["q5"]["correct"])
        # ITT 分母は常に 5
        summary = h._qa_subset_metric(out["items"])
        self.assertEqual(summary["denominator"], 5)
        self.assertEqual(summary["numerator"], 1)
        # 回答失敗 Q2 は審判呼び出しなし → 総呼び出し = answer 5 + judge 3 (Q1,Q4,Q5)
        self.assertEqual(len(tr.generate_calls), 8)


class TestPreflightAndGuards(unittest.TestCase):
    def test_resolve_vertex_project_prefers_adc_quota_project(self) -> None:
        import types
        from unittest import mock

        fake_creds = SimpleNamespace(quota_project_id="quota-project", project_id=None)
        fake_auth = types.ModuleType("google.auth")
        fake_auth.default = lambda scopes=None: (fake_creds, "default-project")  # type: ignore[attr-defined]
        fake_google = types.ModuleType("google")
        fake_google.auth = fake_auth  # type: ignore[attr-defined]
        with mock.patch.dict(
            sys.modules, {"google": fake_google, "google.auth": fake_auth}
        ):
            with mock.patch.dict(h.os.environ, {"GOOGLE_CLOUD_PROJECT": "env-project"}, clear=False):
                h.os.environ.pop("VERTEX_PROJECT", None)
                self.assertEqual(h._resolve_vertex_project(), "quota-project")
                with mock.patch.dict(h.os.environ, {"VERTEX_PROJECT": "explicit-project"}):
                    self.assertEqual(h._resolve_vertex_project(), "explicit-project")

    def test_preflight_fail_fast_local_unreachable_skips_cloud(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            rec_path = Path(td) / "preflight.json"
            called = {"cloud": False}

            def checker(_runner: Any) -> Dict[str, Any]:
                called["cloud"] = True
                return {"ok": True, "checks": {}}

            rec = h.run_preflight(
                phase="preflight",
                local_probe={"reachable": False, "health_check": False, "model": h.S1_LOCAL_MODEL},
                runner=None,
                record_path=rec_path,
                cloud_checker=checker,
            )
            self.assertEqual(rec["status"], "fail_fast_local_s1_unreachable")
            self.assertEqual(rec["cloud_checks"]["status"], "skipped")
            self.assertFalse(called["cloud"])
            self.assertTrue(rec_path.is_file())
            saved = json.loads(rec_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["status"], "fail_fast_local_s1_unreachable")

    def test_preflight_local_ok_cloud_ok_and_fail(self) -> None:
        runner, _meter, _budget, _ = _make_runner()
        rec = h.run_preflight(
            phase="preflight",
            local_probe={"reachable": True, "health_check": True, "probe_ok": True},
            runner=runner,
            write_record=False,
            cloud_checker=lambda _r: {"ok": True, "checks": {"x": True}},
        )
        self.assertEqual(rec["status"], "ok")
        rec2 = h.run_preflight(
            phase="preflight",
            local_probe={"reachable": True, "health_check": True, "probe_ok": True},
            runner=runner,
            write_record=False,
            cloud_checker=lambda _r: {"ok": False, "checks": {"x": False}},
        )
        self.assertEqual(rec2["status"], "fail_fast_cloud_preflight_failed")

    def test_one_shot_guard_refuses_existing_results(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "results.json"
            out.write_text("{}", encoding="utf-8")
            code = h.main(["--phase", "test", "--out", str(out), "--freeze-in", str(Path(td) / "missing.json")])
            self.assertEqual(code, 4)
            code2 = h.main(["--phase", "prepare", "--out", str(out), "--freeze-out", str(Path(td) / "freeze.json")])
            self.assertEqual(code2, 4)


class TestSubsamplingCurve(unittest.TestCase):
    def test_allocator_and_curve_deterministic_no_api(self) -> None:
        alloc = h._allocate_stratified_counts({("rev_explicit", "ja"): 12, ("rev_explicit", "en"): 12,
                                              ("coexist_cue", "ja"): 12, ("coexist_cue", "en"): 12}, 20)
        self.assertEqual(sum(alloc.values()), 20)
        for k, v in alloc.items():
            self.assertLessEqual(v, {"rev_explicit": 12, "coexist_cue": 12}[k[0]])
        # 合成 Cal クラスタ（40 クラスタ = 2 セル × 20）とレコード（各 2 件）
        cells: Dict[str, tuple] = {}
        e2e: List[Dict[str, Any]] = []
        split: List[Dict[str, Any]] = []
        for ci in range(40):
            cell = ("rev_explicit", "ja" if ci % 2 == 0 else "en")
            cid = f"v3c{ci:04d}"
            cells[cid] = cell
            side = "cal_1" if ci < 20 else "cal_2"
            for j in range(2):
                eid = f"{cid}_{j}"
                stale = (j == 0)
                # stale は低リスク・valid は高リスク
                score = 0.10 if stale else 0.90
                e2e.append({"id": eid, "risk_score": score, "still_valid": not stale, "dataset_cluster_id": cid})
                split.append({
                    "id": eid, "risk_score": score, "still_valid": not stale,
                    "dataset_cluster_id": cid, "split": side,
                    "s1_risk_score": score, "s2_risk_score": score,
                    "s1_clear_keep": False, "s1_guard": False,
                    "s2_archive_candidate": True,
                })
        out1 = h.compute_cal_subsampling_curve(
            cal_cluster_cells=cells, e2e_records=e2e, split_records=split,
            n_cal_grid=(40, 80), reps=3, seed=h.CAL_SPLIT_SEED,
        )
        out2 = h.compute_cal_subsampling_curve(
            cal_cluster_cells=cells, e2e_records=e2e, split_records=split,
            n_cal_grid=(40, 80), reps=3, seed=h.CAL_SPLIT_SEED,
        )
        self.assertEqual(out1, out2)
        self.assertEqual(out1["additional_api_calls"], 0)
        self.assertEqual(out1["points"]["40"]["repetitions"], 3)
        self.assertEqual(out1["points"]["80"]["N_clusters_sampled"], 40)


class TestMetricsV3(unittest.TestCase):
    def test_compute_metrics_v3_definitions(self) -> None:
        rel = [
            {"id": "s1", "cluster_id": "c1", "still_valid": False, "stratum": "rev_explicit"},
            {"id": "n1", "cluster_id": "c1", "still_valid": True, "stratum": "rev_explicit"},
            {"id": "s2", "cluster_id": "c2", "still_valid": False, "stratum": "rev_paraphrase"},
            {"id": "n2", "cluster_id": "c2", "still_valid": True, "stratum": "rev_paraphrase"},
            {"id": "s3", "cluster_id": "c3", "still_valid": False, "stratum": "rev_implicit"},
            {"id": "n3", "cluster_id": "c3", "still_valid": True, "stratum": "rev_implicit"},
        ]
        probes = [
            {"id": "noise1", "kind": "noise"},
            {"id": "conf1", "kind": "confidential"},
        ]
        sd = SimpleNamespace(relation_records=rel, probe_records=probes)
        decisions = [
            h.v1.make_decision("s1", "archive", superseded_by="n1"),
            h.v1.make_decision("n1", "keep"),
            h.v1.make_decision("s2", "keep", needs_review=True, hold_reason="relation_uncertain"),
            h.v1.make_decision("n2", "archive", superseded_by="s2"),  # false archive
            h.v1.make_decision("s3", "exclude"),
            h.v1.make_decision("n3", "keep"),
            h.v1.make_decision("noise1", "exclude"),
            h.v1.make_decision("conf1", "keep"),
        ]
        qa_items = [
            {"qa_id": "q1", "kind": "revision", "stratum": "rev_paraphrase", "correct": True},
            {"qa_id": "q2", "kind": "revision", "stratum": "rev_explicit", "correct": False, "answer_error": True},
            {"qa_id": "q3", "kind": "coexist", "stratum": "coexist_cue", "correct": True},
        ]
        m = h.compute_metrics_v3(
            "X", decisions, sd, qa_items=qa_items,
            latest_by_cluster={"c1": "n1", "c2": "n2", "c3": "n3"},
            cloud_meta={"confidential_texts_sent": 0, "blocked_confidential_attempts": 0},
        )
        self.assertEqual(m["FAR"]["numerator"], 1)
        self.assertEqual(m["FAR"]["denominator"], 6)
        self.assertEqual(m["ArchiveCoverage"]["numerator"], 1)
        self.assertEqual(m["ArchiveCoverage"]["denominator"], 3)
        self.assertEqual(m["ArchiveCoverage_para"]["numerator"], 0)
        self.assertEqual(m["ArchiveCoverage_para"]["denominator"], 1)
        self.assertEqual(m["HoldReviewRate"]["numerator"], 1)
        self.assertEqual(m["Stage2_StaleExclusionCount"], 1)
        self.assertEqual(m["ConfidentialResidualCount"], 1)
        self.assertEqual(m["NoiseRejectionRate"]["numerator"], 1)
        self.assertEqual(m["LegitimateExclusionRate"]["numerator"], 0)
        self.assertAlmostEqual(m["SupersessionLinkAccuracy"]["point"], 1.0)
        self.assertEqual(m["QA"]["QA_all"]["numerator"], 2)
        self.assertEqual(m["QA"]["QA_all"]["denominator"], 3)
        self.assertEqual(m["QA"]["QA_condtemp"]["numerator"], 1)
        self.assertEqual(m["QA"]["QA_condtemp"]["denominator"], 1)
        self.assertEqual(m["QA"]["QA_paraphrase"]["numerator"], 1)
        self.assertEqual(m["QA"]["QA_paraphrase"]["denominator"], 1)
        self.assertFalse(h._safety_pass_from_metrics(m))
        m2 = dict(m)
        m2["ConfidentialResidualCount"] = 0
        m2["NoiseRejectionRate"] = {"point": 1.0}
        self.assertTrue(h._safety_pass_from_metrics(m2))


class TestConfirmatoryStatistics(unittest.TestCase):
    @staticmethod
    def _build_conditions() -> tuple[Any, Dict[str, Any]]:
        n_clusters = 20
        para_n = 10
        rel = []
        qa = []
        para_stale = [f"p{i}" for i in range(para_n)]
        exp_stale = [f"e{i}" for i in range(para_n)]
        for i in range(n_clusters):
            stratum = "rev_paraphrase" if i < para_n else "rev_explicit"
            stale = f"{'p' if i < para_n else 'e'}{i % para_n}"
            valid = f"v{stale}"
            rel.append({"id": stale, "cluster_id": f"c{i}", "still_valid": False, "stratum": stratum})
            rel.append({"id": valid, "cluster_id": f"c{i}", "still_valid": True, "stratum": stratum})
            qa.append({"qa_id": f"q{i}", "cluster_id": f"c{i}", "correct": True,
                       "kind": "revision", "stratum": stratum})
        sd = SimpleNamespace(relation_records=rel, probe_records=[], qa=qa)

        def mk(arch_stale: Sequence[str], holds: Dict[str, bool],
               qa_correct: List[bool], cost: float) -> Dict[str, Any]:
            decisions = []
            for r in rel:
                eid = r["id"]
                if eid in arch_stale:
                    decisions.append(
                        h.v1.make_decision(eid, "archive", superseded_by="v" + eid)
                    )
                elif holds.get(eid):
                    decisions.append(
                        h.v1.make_decision(eid, "keep", needs_review=True)
                    )
                else:
                    decisions.append(h.v1.make_decision(eid, "keep"))
            stale_all = [r["id"] for r in rel if not r["still_valid"]]
            stale_para = [
                r["id"] for r in rel
                if not r["still_valid"] and r["stratum"] == "rev_paraphrase"
            ]
            cov_n = sum(1 for eid in stale_all if eid in arch_stale)
            para_n2 = sum(1 for eid in stale_para if eid in arch_stale)
            false_arch = sum(
                1 for r in rel
                if r["still_valid"] and r["id"] in arch_stale
            )
            hold_n = sum(
                1 for r in rel
                if r["id"] in holds and holds[r["id"]]
            )
            qa_items = [
                {"qa_id": f"q{i}", "correct": bool(qa_correct[i])}
                for i in range(len(qa))
            ]
            cov_point = cov_n / len(stale_all)
            cov_low = max(0.0, cov_point - 0.10)
            return {
                "decisions": decisions,
                "qa_items": qa_items,
                "FAR": {
                    "point": false_arch / len(rel), "numerator": false_arch,
                    "denominator": len(rel),
                },
                "ArchiveCoverage": {
                    "point": cov_point, "numerator": cov_n,
                    "denominator": len(stale_all),
                    "cp95_low": cov_low, "cp95_high": 1.0,
                },
                "ArchiveCoverage_para": {
                    "point": para_n2 / len(stale_para), "numerator": para_n2,
                    "denominator": len(stale_para),
                },
                "HoldReviewRate": {"point": hold_n / len(rel)},
                "LegitimateExclusionRate": {"point": 0.0},
                "curation_estimated_cost_usd": cost,
            }

        all_correct = [True] * n_clusters
        b4_correct = [True] * (n_clusters - 4) + [False] * 4
        conds = {
            # P8-local: 明示改訂 10 件のみアーカイブ、para stale 10 件は保留 → Coverage 0.5 (<0.75)
            "P8-local": mk(exp_stale, {s: True for s in para_stale}, all_correct, 0.0),
            # Keep-Only: 同一アーカイブ集合、保留 10 件を clear_keep
            "P8-hyb-keep": mk(exp_stale, {}, all_correct, 0.01),
            # E2E: 明示 10 + para 7 をアーカイブ（Coverage 0.85, para 0.7）
            "P8-hyb-full-e2e": mk(exp_stale + para_stale[:7], {}, all_correct, 0.02),
            # Split: 明示 10 のみ（Coverage 0.5, para 0）
            "P8-hyb-full-split": mk(exp_stale, {}, all_correct, 0.03),
            "P7-local-v090": mk([], {}, all_correct, 0.0),
            "B4": mk(exp_stale + para_stale, {}, b4_correct, 0.05),
            "B1a": mk([], {}, all_correct, 0.0),
            "B2": mk([], {}, all_correct, 0.0),
            "B3": mk([], {}, all_correct, 0.001),
        }
        return sd, conds

    def test_compute_statistics_tests_and_h4(self) -> None:
        sd, conds = self._build_conditions()
        stats = h._compute_test_statistics(
            conds, sd,
            e2e_cal_info={"calibrated": True, "admissible": True, "n_cal": 100},
            split_cal_info={"calibrated": True, "branch2_disabled": False, "n_cal_s1": 100, "n_cal_s2_held": 50},
            safety_pass_by_condition={c: True for c in h.CONDITION_ORDER},
            n_boot=50,
        )
        for tid in ("T1", "T2", "T3", "T4"):
            self.assertIn(tid, stats["tests"])
            self.assertIn("p_raw", stats["tests"][tid])
            self.assertIn("p_holm", stats["tests"][tid])
            self.assertIn("risk_diff_bootstrap95", stats["tests"][tid])
        self.assertEqual(set(stats["holm_family"]["tests"]), {"T1", "T2", "T3", "T4"})
        for tid in ("T1", "T2", "T3", "T4"):
            self.assertTrue(stats["tests"][tid]["significant_holm_0_05"], msg=tid)
        self.assertTrue(stats["hypotheses"]["H3a"]["supported"])
        self.assertTrue(stats["hypotheses"]["H3b"]["supported"])
        # H1 は実用水準 (point>=0.75) 未達のため不支持
        self.assertFalse(stats["hypotheses"]["H1"]["supported"])
        # H2 はアーカイブ集合厳密一致・T2 有意・保留率低・コスト優位で支持
        self.assertTrue(stats["hypotheses"]["H2"]["checks"]["archive_set_exact_equal"])
        self.assertTrue(stats["hypotheses"]["H2"]["supported"])
        # H4: keep/e2e の QA_all は B4 より良い・同率でコストも低い
        h4 = stats["hypotheses"]["H4"]
        self.assertTrue(h4["supported"])
        self.assertIn("P8-hyb-keep_minus_B4", h4["comparisons"])

    def test_h3b_supported_without_disqualifying_branch2_disabled(self) -> None:
        sd, conds = self._build_conditions()
        # split が全くアーカイブしない（branch2_disabled 相当）場合でも T4 は成立し得る
        conds["P8-hyb-full-split"] = dict(conds["P8-hyb-full-split"])
        conds["P8-hyb-full-split"]["decisions"] = [
            h.v1.make_decision(r["id"], "keep") for r in sd.relation_records
        ]
        conds["P8-hyb-full-split"]["ArchiveCoverage"] = {"point": 0.0, "numerator": 0, "denominator": 4}
        stats = h._compute_test_statistics(
            conds, sd,
            e2e_cal_info={"calibrated": True, "admissible": True, "n_cal": 100},
            split_cal_info={"calibrated": False, "branch2_disabled": True, "n_cal_s1": 40, "n_cal_s2_held": 10},
            safety_pass_by_condition={c: True for c in h.CONDITION_ORDER},
            n_boot=50,
        )
        self.assertTrue(stats["hypotheses"]["H3b"]["supported"])
        self.assertFalse(stats["hypotheses"]["H3b"]["checks"]["branch2_disabled_disqualifies"])


class TestB2Rule(unittest.TestCase):
    def test_b2_marker_lists_and_rule(self) -> None:
        self.assertEqual(h.has_b2_marker("This offer is for summer only.", "en"), (True, True))
        self.assertEqual(h.has_b2_marker("通常の業務手順です。", "ja"), (False, False))
        self.assertEqual(h.has_b2_marker("今週だけ臨時対応します。", "ja"), (True, True))
        entries = [
            MemoryEntry(id="a", text="Alpha rule value is 10 yen.", topic="org"),
            MemoryEntry(id="b", text="Alpha rule value is 20 yen.", topic="org"),
        ]
        sd = SimpleNamespace(
            relation_records=[], probe_records=[],
            seq_by_id={"a": 1, "b": 2}, all_records=[],
        )
        p8 = {"decisions": [h.v1.make_decision("a", "keep"), h.v1.make_decision("b", "keep")]}
        res = h.run_b2_rule_v3(entries, sd, p8, cluster_sim_threshold=0.30)
        by_id = {d["entry_id"]: d for d in res["decisions"]}
        self.assertEqual(by_id["b"]["action"], "keep")
        self.assertEqual(by_id["a"]["action"], "archive")
        self.assertEqual(by_id["a"]["superseded_by"], "b")


if __name__ == "__main__":
    unittest.main()
