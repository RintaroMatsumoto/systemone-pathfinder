# -*- coding: utf-8 -*-
"""Paper 5 Stage 3 ハーネスのユニット・統合（モック API）テスト。"""

from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "experiments"))

from p5_stage3_api import (  # noqa: E402
    Budget,
    BudgetExceeded,
    ResponseCache,
    clopper_pearson,
    holm_bonferroni,
    latency_stats,
    sanitize_error,
)
from systemone_pathfinder.client import ContentPart, SystemOneResponse, state_to_text  # noqa: E402

DATA_DIR = ROOT / "experiments" / "data" / "p5_main"


class TestStage3HarnessUnits(unittest.TestCase):
    """API を呼ばないハーネス部品の検証。"""

    def test_budget_limit_and_cost_summary(self) -> None:
        b = Budget(max_api_calls=2)
        b.reserve()
        b.record({"model": "gemini-decision-2", "input_tokens": 1000, "output_tokens": 0, "estimated_cost_usd": 0.0001})
        b.reserve()
        b.record({"model": "gemini-3.8-flash", "input_tokens": 2000, "output_tokens": 100, "estimated_cost_usd": 0.002})
        with self.assertRaises(BudgetExceeded):
            b.reserve()
        s = b.summary()
        self.assertEqual(s["api_calls"], 2)
        self.assertEqual(s["input_tokens"], 3000)
        self.assertAlmostEqual(s["estimated_cost_usd"], 0.0021, places=5)
        self.assertIn("gemini-3.8-flash", s["by_model"])

    def test_response_cache_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cache = ResponseCache(Path(td))
            key = cache.make_key("vertex", "gemini-3.8-flash", {"prompt": "hi"})
            self.assertIsNone(cache.get(key))
            cache.put(key, {"text": "ok", "input_tokens": 12})
            hit = cache.get(key)
            self.assertIsNotNone(hit)
            assert hit is not None
            self.assertEqual(hit["text"], "ok")

    def test_sanitize_error_removes_secrets(self) -> None:
        fake_google_key = "AI" + "za" + "SYNTHETICKEY12345"
        msg = f"HTTP 403 projects/my-secret-proj/locations Bearer ya29.SECRET {fake_google_key} key=abc123"
        clean = sanitize_error(msg, project="my-secret-proj")
        self.assertNotIn("my-secret-proj", clean)
        self.assertNotIn("ya29.SECRET", clean)
        self.assertNotIn(fake_google_key, clean)
        self.assertNotIn("abc123", clean)
        self.assertIn("<redacted>", clean)

    def test_holm_bonferroni_and_ci(self) -> None:
        res = holm_bonferroni({"a": 0.01, "b": 0.04, "c": 0.03})
        self.assertAlmostEqual(res["a"]["holm_adjusted_p"], 0.03)
        self.assertAlmostEqual(res["c"]["holm_adjusted_p"], 0.06)
        self.assertAlmostEqual(res["b"]["holm_adjusted_p"], 0.06)
        lo, hi = clopper_pearson(8, 10)
        self.assertLess(lo, 0.8)
        self.assertGreater(hi, 0.8)

    def test_latency_stats(self) -> None:
        stats = latency_stats([10, 12, 11, 13, 100])
        self.assertEqual(stats["n"], 5)
        self.assertEqual(stats["median_ms"], 12.0)
        self.assertGreaterEqual(stats["outlier_count"], 1)

    def test_dry_run_estimate_contract(self) -> None:
        if not (DATA_DIR / "manifest.json").exists():
            self.skipTest("p5_main manifest not generated")
        from exp_p5_stage3_main import Runner
        import argparse
        args = argparse.Namespace(workers=4, max_api_calls=6000, opencode_key_file=None, vertex_project=None)
        runner = Runner(args)
        est = runner.dry_run_estimate()
        self.assertTrue(est["approval_required"])
        self.assertTrue(est["leak_check"]["passed"])
        self.assertEqual(est["leak_check"]["sha256_overlap_count"], 0)
        self.assertGreater(est["estimated_calls_total"], 1000)
        self.assertEqual(est["dataset_counts"]["v1_files"], 150)
        self.assertEqual(est["dataset_counts"]["v2_docs"], 64)
        self.assertEqual(est["dataset_counts"]["v3_inbox"], 45)


class _FakeApi:
    """ネットワークなしで Runner 全経路を検証するための決定的モック API。"""

    def __init__(self, media_supported: bool = True) -> None:
        self.media_embedding_supported = media_supported
        self.call_count = 0

    def make_opencode_client(self, model: str = "gemini-decision-2", tag: str = "core-adapter") -> Any:
        return _FakeDecisionClient(self, model)

    def call_opencode(self, model: str, state: Any, questions: Dict[str, Any], *, tag: str = "", allow_cache: Optional[bool] = None) -> Dict[str, Any]:
        self.call_count += 1
        return {"answers": _fake_answers(state, questions), "input_tokens": 1200, "output_tokens": 0, "latency_ms": 1.0, "cache_hit": False}

    def call_vertex(self, model: str, parts: Sequence[ContentPart], prompt: str, **kwargs: Any) -> Dict[str, Any]:
        self.call_count += 1
        if "target_id" in prompt:
            text = json.dumps({"target_id": "abstain", "abstain": True, "confidence": 0.4})
        elif '"answer"' in prompt or "JSON" in prompt and "answer" in prompt:
            text = json.dumps({"answer": "0", "confidence": 0.5})
        else:
            text = json.dumps({"summary": "mock"})
        return {"text": text, "input_tokens": 1500, "output_tokens": 40, "latency_ms": 2.0, "cache_hit": False}

    @staticmethod
    def _vec(seed: str) -> List[float]:
        h = hashlib.sha256(seed.encode("utf-8")).digest()
        return [((h[i] / 255.0) + 0.05) for i in range(16)]

    def call_embedding(self, text: str, *, task_type: str = "RETRIEVAL_QUERY", tag: str = "", allow_cache: Optional[bool] = None) -> Dict[str, Any]:
        self.call_count += 1
        return {"values": self._vec(text), "input_tokens": 20, "output_tokens": 0, "latency_ms": 1.0, "cache_hit": False}

    def call_embedding_media(self, part: ContentPart, *, task_type: str = "RETRIEVAL_DOCUMENT", tag: str = "", allow_cache: Optional[bool] = None) -> Dict[str, Any]:
        if not self.media_embedding_supported:
            from p5_stage3_api import MediaEmbeddingUnsupported
            raise MediaEmbeddingUnsupported("HTTP 400")
        self.call_count += 1
        name = part.filename or ""
        topic = 0
        if name.startswith("slide_"):
            try:
                idx = int(name.replace("slide_", "").replace(".png", ""))
                topic = ((idx - 1) % 40) // 4 if idx <= 40 else 10 + (idx % 10)
            except ValueError:
                topic = 0
        vec = [0.01] * 16
        vec[topic % 16] = 1.0
        return {"values": vec, "input_tokens": 300, "output_tokens": 0, "latency_ms": 1.0, "cache_hit": False}


class _FakeDecisionClient:
    def __init__(self, api: _FakeApi, model: str) -> None:
        self._api = api
        self._model = model
        self.call_count = 0

    def decide(self, state: Any, questions: Dict[str, Dict[str, Any]]) -> SystemOneResponse:
        self.call_count += 1
        self._api.call_count += 1
        return SystemOneResponse(answers=_fake_answers(state, questions), latency_ms=1.0, input_tokens=1200, output_tokens=0)


def _fake_answers(state: Any, questions: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    try:
        text = state_to_text(state)
    except Exception:  # noqa: BLE001
        text = str(state)
    low = text.lower()
    out: Dict[str, Any] = {}
    for qid, spec in questions.items():
        qtype = spec.get("type", "noul")
        instr = str(spec.get("instructions", "")).lower()
        if qtype == "choice":
            criteria = list((spec.get("criteria") or {}).keys())
            if not criteria:
                out[qid] = {"choice": "", "probabilities": {}, "confidence": 0.0}
                continue
            if "first" in criteria and "second" in criteria:
                probs = {"first": 0.8, "second": 0.2}
            else:
                probs = {c: 1.0 / len(criteria) for c in criteria}
            out[qid] = {"choice": max(probs, key=lambda k: probs[k]), "probabilities": probs, "confidence": 0.8}
        else:
            if "is_sufficient" in qid or "contain relevant evidence" in instr:
                p = 0.8 if ("visual" in low or "mock" in low or "slide" in low) else 0.2
            elif "should target" in instr or "come before" in instr or "before pivot" in instr:
                p = 0.7
            elif "strictly belong" in instr or "belongs_to_folder" in qid:
                p = 0.75 if ("receipt" in low or "invoice" in low or "ui" in low or "diagram" in low) else 0.25
            elif "kept" in instr or "keep_" in qid:
                p = 0.9 if "slide_" in low else 0.2
            else:
                p = 0.6
            out[qid] = {"noul": p, "probability": p, "confidence": p}
    return out


class TestStage3HarnessIntegrationMock(unittest.TestCase):
    """モック API で Exp V1–V4 の全経路が完走することを検証する（実データ必要・skip 可）。"""

    @classmethod
    def setUpClass(cls) -> None:
        if not (DATA_DIR / "manifest.json").exists():
            raise unittest.SkipTest("p5_main data not generated")
        import argparse
        import tempfile
        from unittest import mock
        from exp_p5_stage3_main import Runner
        cls._tmpdir = tempfile.TemporaryDirectory()
        cls._latency_patch = mock.patch(
            "exp_p5_stage3_main.LATENCY_JSON", Path(cls._tmpdir.name) / "latency_mock.json"
        )
        cls._latency_patch.start()
        args = argparse.Namespace(workers=4, max_api_calls=6000, opencode_key_file=None, vertex_project=None)
        cls.runner = Runner(args)
        cls.runner.api = _FakeApi()
        cls.runner.media_embedding_supported = True
        cls.runner.ocr.extract_file = lambda path, force=False: {"text": f"mock OCR text for {Path(path).name}", "method": "fake"}
        cls.v1 = cls.runner.run_v1()
        cls.v2 = cls.runner.run_v2()
        cls.v3 = cls.runner.run_v3()
        cls.v4 = cls.runner.run_v4(cls.v1)
        cls.stats = cls.runner.build_stats_summary(cls.v1, cls.v2, cls.v3, cls.v4)

    @classmethod
    def tearDownClass(cls) -> None:
        if hasattr(cls, "_latency_patch"):
            cls._latency_patch.stop()
        if hasattr(cls, "_tmpdir"):
            cls._tmpdir.cleanup()

    def test_v1_shapes_and_paired_tests(self) -> None:
        self.assertIn("proposed_visual_system1", self.v1["conditions"])
        self.assertIn("C1_proposed_vs_ocr_visual", self.v1["paired_tests"])
        self.assertEqual(self.v1["conditions"]["proposed_visual_system1"]["summaries"]["visual"]["n"], 12)
        self.assertIn("q_star_vis", self.v1)
        self.assertIn("embedding_audit", self.v1)

    def test_v2_shapes(self) -> None:
        self.assertEqual(self.v2["conditions"]["naive_rag"]["db_size"], 64)
        self.assertEqual(self.v2["conditions"]["visual_prerag"]["n_qa"], 16)
        self.assertIn("C2_visual_prerag_vs_naive_qa", self.v2["paired_tests"])
        self.assertLessEqual(self.v2["conditions"]["visual_prerag"]["db_size"], 64)

    def test_v3_shapes(self) -> None:
        self.assertEqual(self.v3["conditions"]["embedding_gnn_closed_set"]["summary"]["n_total"], 45)
        self.assertEqual(self.v3["conditions"]["embedding_gnn_closed_set"]["summary"]["ood_misplacement_rate"], 1.0)
        self.assertIn("C3_visual_vs_embedding_correct_handling", self.v3["paired_tests"])

    def test_v4_shapes_and_holm(self) -> None:
        self.assertEqual(self.v4["boundary1_resolution_font_rotation"]["n_cases"], 12)
        self.assertEqual(self.v4["boundary2_micro_digit_revision"]["n_pairs"], 10)
        self.assertTrue(self.v4["boundary3_strict_privacy"]["fail_closed"])
        self.assertEqual(self.v4["boundary3_strict_privacy"]["external_transmissions"], 0)
        self.assertEqual(self.v4["latency_probe"]["n_calls_per_layer"], 20)
        self.assertEqual(len(self.stats["primary_confirmatory_holm"]), 4)


if __name__ == "__main__":
    unittest.main()
