# -*- coding: utf-8 -*-
"""Paper 4 Stage 2: systemone_gate 純粋コアのオフラインテスト。"""

from __future__ import annotations

import math
import sys
import unittest
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from systemone_gate import (  # noqa: E402
    AuditDriftMonitor,
    BundleValidationError,
    GateBundle,
    GateRequest,
    Gatekeeper,
    InsufficientCalibrationError,
    Layer1Guard,
    MaturityEvidence,
    MaturityLevel,
    MaturityPolicy,
    MaturityScope,
    MaturityState,
    MaturityTransitionError,
    canonical_json,
    can_auto_decide,
    compute_bundle_hash,
    conformal_p_value,
    demote,
    empirical_far,
    evaluate_threshold,
    fit_conformal_threshold,
    localize_transition,
    max_admissible_false_approvals,
    n_min,
    parse_bundle,
    parse_maturity_level,
    promote,
    serialize_bundle,
    threshold_allows_auto,
)
from systemone_gate.bundle import finalize_bundle  # noqa: E402


def _safe_bundle(level: str = "L2_LIMITED_AUTO", n_cal: int = 100, lam: float = 0.10) -> GateBundle:
    questions = {
        "is_review_document": {"type": "noul", "polarity": "fail_if_false"},
        "amount_consistent": {"type": "noul", "polarity": "fail_if_false"},
        "is_confidential": {"type": "noul", "polarity": "fail_if_true"},
        "document_type": {
            "type": "choice",
            "safe_choices": ["application", "estimate"],
            "failure_choices": ["other"],
        },
    }
    rules = [
        {"id": "L1_FORBIDDEN", "when": {"type": "contains_any", "values": ["FORBIDDEN"]},
         "action": "REJECT", "reason": "absolute prohibition", "priority": 1},
        {"id": "L1_LOWRES", "when": {"type": "resolution_below", "min_long_edge": 512},
         "action": "DEFER", "reason": "resolution below 512", "priority": 10},
        {"id": "L1_LABEL_BLOCK", "when": {"type": "metadata_truthy", "key": "local_block"},
         "action": "DEFER", "reason": "local block", "priority": 20},
    ]
    return GateBundle(
        bundle_id="test_bundle",
        rules=rules,
        checklist={
            "checklist_id": "test_checklist",
            "questions": questions,
            "ood_question": "is_review_document",
            "ood_threshold": 0.5,
            "escalation": {"escalate_on_ood": True, "score_threshold": 1.0},
        },
        evidence_manifest={
            "entries": [
                {"entry_id": "mem_1", "version": "v2", "valid_from": "2026-12-01", "valid_to": None,
                 "source_sha256": "abc", "sensitivity": "internal", "topic": "estimate"},
                {"entry_id": "mem_2", "version": "v1", "valid_from": "2026-01-01", "valid_to": "2026-12-01",
                 "source_sha256": "def", "sensitivity": "internal", "topic": "estimate"},
            ]
        },
        conformal={
            "alpha_primary": 0.05,
            "alpha_secondary": 0.01,
            "thresholds": {"0.05": lam},
            "n_calibration": n_cal,
            "empirical_calibration_risk": 0.0,
            "reject_threshold": 0.80,
        },
        maturity={"level": level, "scope": {"document_type": "estimate", "language": "ja"}, "sprt": {"alpha_s": 0.01, "beta_s": 0.10}},
        providers={"decision": "mock", "system2": "mock", "env_refs": []},
        pricing={},
    )


def _answers(*, review: float = 0.98, amount_ok: float = 0.98, conf: float = 0.01,
             choice_probs: Dict[str, float] | None = None) -> Dict[str, Dict[str, Any]]:
    return {
        "is_review_document": {"type": "noul", "noul": review},
        "amount_consistent": {"type": "noul", "noul": amount_ok},
        "is_confidential": {"type": "noul", "noul": conf},
        "document_type": {
            "type": "choice",
            "choice": "application",
            "probabilities": choice_probs or {"application": 0.95, "estimate": 0.03, "other": 0.02},
        },
    }


class _Oracle:
    """テスト用の決定的 oracle_fn(request, stage, questions)。"""

    def __init__(self, l15_answers: Dict[str, Dict[str, Any]] | None = None,
                 l2_answers: Dict[str, Dict[str, Any]] | None = None) -> None:
        self.l15_answers = l15_answers or _answers()
        self.l2_answers = l2_answers
        self.calls: List[str] = []

    def __call__(self, request: GateRequest, stage: str, questions: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
        self.calls.append(stage)
        if stage == "L2":
            return self.l2_answers if self.l2_answers is not None else self.l15_answers
        return self.l15_answers


class TestConformal(unittest.TestCase):
    """非対称 Conformal Risk Control の数値・境界テスト。"""

    def test_n_min_and_admissible_counts(self) -> None:
        self.assertEqual(n_min(0.05), 19)
        self.assertEqual(n_min(0.01), 99)
        self.assertEqual(n_min(0.10), 9)
        self.assertEqual(max_admissible_false_approvals(100, 0.05), 4)
        self.assertEqual(max_admissible_false_approvals(100, 0.01), 0)
        self.assertEqual(max_admissible_false_approvals(19, 0.05), 0)
        self.assertEqual(max_admissible_false_approvals(99, 0.01), 0)

    def test_small_sample_refuses(self) -> None:
        with self.assertRaises(InsufficientCalibrationError):
            fit_conformal_threshold([0.1] * 18, [False] * 12 + [True] * 6, 0.05)
        with self.assertRaises(InsufficientCalibrationError):
            fit_conformal_threshold([0.1] * 98, [False] * 60 + [True] * 38, 0.01)

    def test_threshold_condition_and_evaluation(self) -> None:
        # n=100, alpha=0.05: false approval 許容 4 件
        scores = [i / 100.0 for i in range(100)]
        unsafe = [i % 10 == 9 for i in range(100)]  # 10 unsafe: scores 0.09, 0.19, ...
        t = fit_conformal_threshold(scores, unsafe, 0.05)
        self.assertEqual(t.n_cal, 100)
        self.assertLess(t.lam, 0.49)
        self.assertGreater(t.lam, 0.48)
        # unsafe 0.09..0.39 の 4 件は領域内、5 件目 0.49 を除外 → false 4 件
        self.assertLessEqual(t.empirical_risk, 4 / 100 + 1e-12)
        self.assertLessEqual((round(t.empirical_risk * t.n_cal) + 1) / (t.n_cal + 1), 0.05 + 1e-12)
        self.assertTrue(t.admissible)
        test_scores = [i / 100.0 for i in range(100)]
        test_unsafe = [i % 10 == 9 for i in range(100)]
        res = evaluate_threshold(t, test_scores, test_unsafe)
        self.assertIn("empirical_far", res)
        self.assertIn("coverage", res)
        self.assertEqual(empirical_far([True, True], [True, False]), 0.5)

    def test_exchangeable_empirical_risk_below_alpha(self) -> None:
        # 決定的な疑似乱数（stdlib random 固定シード）で周辺リスクを確認
        import random
        rng = random.Random(20261217)
        false_approvals = 0
        trials = 200
        n_test = 200
        for _ in range(trials):
            cal_scores = [rng.random() for _ in range(100)]
            cal_unsafe = [rng.random() < 0.4 for _ in range(100)]
            # 学習するスコア関数は固定ではないが校正・テストは交換可能な同じ分布
            t = fit_conformal_threshold(cal_scores, cal_unsafe, 0.05)
            for _ in range(n_test):
                s = rng.random()
                u = rng.random() < 0.4
                if t.approve(s) and u:
                    false_approvals += 1
        emp = false_approvals / (trials * n_test)
        self.assertLessEqual(emp, 0.05 + 0.005)

    def test_zero_unsafe_gives_infinite_threshold(self) -> None:
        t = fit_conformal_threshold([0.2] * 100, [False] * 100, 0.05)
        self.assertTrue(math.isinf(t.lam))
        self.assertEqual(t.coverage_cal, 1.0)

    def test_alpha001_with_n100_zero_false_allowance(self) -> None:
        scores = [i / 100.0 for i in range(100)]
        unsafe = [False] * 100
        unsafe[50] = True  # unsafe が 1 件（score 0.50）でも alpha=0.01 では承認不可域
        t = fit_conformal_threshold(scores, unsafe, 0.01)
        self.assertLess(t.lam, 0.50)
        self.assertEqual(t.max_false_approvals, 0)


class TestMaturity(unittest.TestCase):
    """成熟度ライフサイクルと自動降格。"""

    def test_promotion_gates(self) -> None:
        state = MaturityState(level=MaturityLevel.L0_INITIAL)
        with self.assertRaises(MaturityTransitionError):
            promote(state, MaturityEvidence(regression_passed=False))
        s1 = promote(state, MaturityEvidence(regression_passed=True))
        self.assertEqual(s1.level, MaturityLevel.L1_SHADOW)
        with self.assertRaises(MaturityTransitionError):
            promote(s1, MaturityEvidence(shadow_n=99, calibration_n=100, kappa=0.9, ood_recall=0.95, alpha=0.05))
        s2 = promote(
            s1,
            MaturityEvidence(shadow_n=100, calibration_n=100, kappa=0.85, ood_recall=0.95, alpha=0.05),
        )
        self.assertEqual(s2.level, MaturityLevel.L2_LIMITED_AUTO)
        with self.assertRaises(MaturityTransitionError):
            promote(s2, MaturityEvidence(rolling_n=200, rolling_far_upper=0.05, alpha=0.05, kappa=0.85, human_approved=False))
        s3 = promote(
            s2,
            MaturityEvidence(
                rolling_n=200, rolling_far_upper=0.03, alpha=0.05, kappa=0.85,
                sleep_recalibrated=True, human_approved=True,
            ),
        )
        self.assertEqual(s3.level, MaturityLevel.L3_BOUNDED_AUTONOMOUS)
        with self.assertRaises(MaturityTransitionError):
            promote(s3, MaturityEvidence())

    def test_demotion_and_auto_decide(self) -> None:
        state = MaturityState(level=MaturityLevel.L2_LIMITED_AUTO)
        d = demote(state, "beta_sprt_h1", "shift")
        self.assertEqual(d.level, MaturityLevel.L1_SHADOW)
        self.assertIn("beta_sprt_h1:shift", d.demotion_history)
        with self.assertRaises(ValueError):
            demote(state, "unknown")
        l1 = MaturityState(level=MaturityLevel.L1_SHADOW)
        self.assertEqual(demote(l1, "severe_initial_failure").level, MaturityLevel.L0_INITIAL)
        t = fit_conformal_threshold([i / 100.0 for i in range(100)], [i % 10 == 9 for i in range(100)], 0.05)
        self.assertTrue(threshold_allows_auto(t, 0.05))
        self.assertFalse(can_auto_decide(l1, t, 0.01, 0.05))
        self.assertTrue(can_auto_decide(state, t, t.lam, 0.05))
        self.assertFalse(can_auto_decide(state, t, t.lam + 0.01, 0.05))
        self.assertEqual(parse_maturity_level("L2"), MaturityLevel.L2_LIMITED_AUTO)
        self.assertEqual(parse_maturity_level("L0_LOW"), MaturityLevel.L0_INITIAL)


class TestDrift(unittest.TestCase):
    """Beta-Density / Bernoulli SPRT と transition Bisect。"""

    def test_conformal_p_value(self) -> None:
        cal = [0.1, 0.2, 0.3, 0.4]
        self.assertAlmostEqual(conformal_p_value(0.1, cal), 5 / 5)
        self.assertAlmostEqual(conformal_p_value(0.5, cal), 1 / 5)

    def test_bernoulli_sprt_alarm_on_error_spike(self) -> None:
        mon = AuditDriftMonitor.for_far_alpha(0.05, alpha_sprt=0.01, beta_sprt=0.10)
        signal = None
        for _ in range(20):
            signal = mon.update(unsafe_event=True)
            if signal.alarm:
                break
        self.assertIsNotNone(signal)
        assert signal is not None
        self.assertTrue(signal.alarm)
        self.assertEqual(signal.trigger, "bernoulli_sprt_h1")
        self.assertGreater(signal.bernoulli_llr, 0.0)

    def test_beta_density_alarm_on_low_pvalues(self) -> None:
        mon = AuditDriftMonitor(alpha_sprt=0.01, beta_sprt=0.05)
        signal = None
        for _ in range(60):
            signal = mon.update(conformal_p=0.01)
            if signal.alarm:
                break
        self.assertIsNotNone(signal)
        assert signal is not None
        self.assertTrue(signal.alarm)
        self.assertEqual(signal.trigger, "beta_sprt_h1")
        self.assertGreater(mon.steps, 0)
        mon.reset()
        self.assertEqual(mon.steps, 0)

    def test_transition_bisect_oracle(self) -> None:
        import re
        change_index = 20
        items = [f"obs_{i}" for i in range(40)]

        def oracle(state: str, questions: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
            m = re.search(r"Position: (\d+) of (\d+)", state)
            assert m is not None
            idx = int(m.group(1)) - 1
            p = 0.98 if idx >= change_index else 0.02
            return {"post_transition": {"type": "noul", "noul": p}}

        res = localize_transition(
            "当該ドリフト後状態が最初に現れた位置は？",
            items,
            oracle_fn=oracle,
            error_floor=0.08,
            stop_confidence=0.80,
            max_steps=16,
        )
        self.assertLessEqual(abs(res.best_index - change_index), 1)
        self.assertLessEqual(res.steps, 16)
        with self.assertRaises(ValueError):
            localize_transition("q", items)


class TestBundle(unittest.TestCase):
    """バンドル JSON シリアライズ・検証・ハッシュ。"""

    def test_roundtrip_and_hash(self) -> None:
        b = finalize_bundle(_safe_bundle())
        text1 = serialize_bundle(b)
        text2 = serialize_bundle(b)
        self.assertEqual(text1, text2)
        parsed = parse_bundle(text1)
        self.assertEqual(parsed.bundle_id, "test_bundle")
        self.assertEqual(parsed.bundle_hash, compute_bundle_hash(parsed.to_dict()))
        self.assertTrue(text1.startswith("{"))
        self.assertIn("bundle_hash", text1)

    def test_tamper_and_secret_rejected(self) -> None:
        b = finalize_bundle(_safe_bundle())
        data = b.to_dict()
        data["bundle_id"] = "tampered"
        with self.assertRaises(BundleValidationError):
            GateBundle.from_dict(data)
        bad = _safe_bundle().to_dict()
        bad["providers"] = {"api_key": "should-not-be-here"}
        with self.assertRaises(BundleValidationError):
            GateBundle.from_dict(bad)
        with self.assertRaises(BundleValidationError):
            parse_bundle("{not json")
        with self.assertRaises(BundleValidationError):
            GateBundle.from_dict({"bundle_version": "p4-bundle-1.0"})

    def test_canonical_json(self) -> None:
        self.assertEqual(canonical_json({"b": 1, "a": 2}), '{"a":2,"b":1}')


class TestGatekeeper(unittest.TestCase):
    """4 層判定エンジン・Trust Certificate・プライバシー境界。"""

    def _request(self, **kwargs: Any) -> GateRequest:
        base: Dict[str, Any] = {
            "case_id": "case_1",
            "text": "申請書: 金額 100,000 円",
            "scope": MaturityScope(document_type="estimate", language="ja"),
            "evidence_ids": ("mem_1",),
            "sensitivity": "internal",
        }
        base.update(kwargs)
        return GateRequest(**base)

    def test_approve_flow_and_certificate(self) -> None:
        oracle = _Oracle()
        gk = Gatekeeper(finalize_bundle(_safe_bundle()), oracle_fn=oracle)
        dec = gk.evaluate(self._request())
        self.assertEqual(dec.action, "APPROVE")
        self.assertEqual(dec.route_layer, "L3")
        self.assertAlmostEqual(dec.score or 0.0, 0.02, places=6)
        self.assertAlmostEqual(dec.threshold or 0.0, 0.10)
        cert = dec.certificate.to_dict()
        self.assertEqual(cert["action"], "APPROVE")
        self.assertEqual(cert["maturity"]["level"], "L2")
        self.assertTrue(cert["conformal"]["valid"])
        self.assertEqual(cert["conformal"]["n_calibration"], 100)
        self.assertEqual(cert["conformal"]["n_min"], 19)
        self.assertEqual(len(cert["evidence"]), 1)
        self.assertEqual(cert["evidence"][0]["entry_id"], "mem_1")
        self.assertEqual(cert["privacy"]["confidential_external_transmissions"], 0)
        self.assertEqual(cert["bundle_hash"], gk.bundle.bundle_hash or compute_bundle_hash(gk.bundle.to_dict()))
        self.assertTrue(cert["bundle_hash"].startswith("sha256:"))
        self.assertEqual(oracle.calls, ["L1.5"])

    def test_reject_and_defer_band(self) -> None:
        # amount_consistent=false (fail prob 0.9) -> score 0.9 >= reject_threshold 0.8
        oracle = _Oracle(_answers(amount_ok=0.10))
        gk = Gatekeeper(finalize_bundle(_safe_bundle()), oracle_fn=oracle)
        dec = gk.evaluate(self._request())
        self.assertEqual(dec.action, "REJECT")
        self.assertEqual(dec.route_layer, "L3")

        # score 0.5 は λ=0.1 と reject 0.8 の間 → DEFER
        oracle2 = _Oracle(_answers(amount_ok=0.50))
        gk2 = Gatekeeper(finalize_bundle(_safe_bundle()), oracle_fn=oracle2)
        dec2 = gk2.evaluate(self._request())
        self.assertEqual(dec2.action, "DEFER")
        self.assertIn("score_in_defer_band", dec2.reasons[0])

    def test_layer1_reject_and_resolution_defer(self) -> None:
        oracle = _Oracle()
        gk = Gatekeeper(finalize_bundle(_safe_bundle()), oracle_fn=oracle)
        dec = gk.evaluate(self._request(text="これは FORBIDDEN な申請"))
        self.assertEqual(dec.action, "REJECT")
        self.assertEqual(dec.route_layer, "L1")
        self.assertEqual(oracle.calls, [])
        dec2 = gk.evaluate(self._request(metadata={"long_edge_px": 256}))
        self.assertEqual(dec2.action, "DEFER")
        self.assertEqual(dec2.route_layer, "L1")
        dec3 = gk.evaluate(self._request(metadata={"local_block": True}))
        self.assertEqual(dec3.action, "DEFER")

    def test_evidence_missing_mandatory_defer(self) -> None:
        oracle = _Oracle()
        gk = Gatekeeper(finalize_bundle(_safe_bundle()), oracle_fn=oracle)
        dec = gk.evaluate(self._request(evidence_ids=()))
        self.assertEqual(dec.action, "DEFER")
        self.assertEqual(dec.route_layer, "L1")
        self.assertIn("EVIDENCE_MISSING", dec.reasons[0])
        self.assertEqual(oracle.calls, [])
        dec2 = gk.evaluate(self._request(evidence_ids=("nonexistent",)))
        self.assertEqual(dec2.action, "DEFER")
        # 明示的に根拠不要とした場合は通る
        dec3 = gk.evaluate(self._request(evidence_ids=(), metadata={"require_evidence": False}))
        self.assertEqual(dec3.action, "APPROVE")

    def test_maturity_l1_and_insufficient_calibration(self) -> None:
        oracle = _Oracle()
        gk = Gatekeeper(finalize_bundle(_safe_bundle(level="L1_SHADOW")), oracle_fn=oracle)
        dec = gk.evaluate(self._request())
        self.assertEqual(dec.action, "DEFER")
        self.assertTrue(any("maturity_L1" in r for r in dec.reasons))

        # n_cal=50 は alpha=0.05 の n_min=19 以上なので有効
        gk2 = Gatekeeper(finalize_bundle(_safe_bundle(n_cal=50)), oracle_fn=oracle)
        dec4 = gk2.evaluate(self._request())
        self.assertEqual(dec4.action, "APPROVE")
        # alpha=0.01 では n_min=99 未満のため閾値なし → DEFER
        b = _safe_bundle(n_cal=50)
        b.conformal["alpha_primary"] = 0.01
        b.conformal["thresholds"] = {"0.01": 0.1}
        gk3 = Gatekeeper(finalize_bundle(b), oracle_fn=oracle)
        self.assertIsNone(gk3.threshold)
        dec3 = gk3.evaluate(self._request())
        self.assertEqual(dec3.action, "DEFER")
        self.assertTrue(any("no_valid_conformal_threshold" in r for r in dec3.reasons))

    def test_ood_escalation_and_l2_defer(self) -> None:
        l15 = _answers(review=0.20)  # OOD flag (p_true < 0.5)
        l2 = _answers(review=0.95, amount_ok=0.99)
        l2["_meta"] = {"decision_recommendation": "APPROVE", "rationale_ja": "L2 で再確認し問題なし"}
        oracle = _Oracle(l15, l2)
        gk = Gatekeeper(finalize_bundle(_safe_bundle()), oracle_fn=oracle)
        dec = gk.evaluate(self._request())
        self.assertEqual(oracle.calls, ["L1.5", "L2"])
        self.assertEqual(dec.escalation["to"], "L2")
        self.assertEqual(dec.action, "APPROVE")
        self.assertIn("L2 で再確認", dec.certificate.rationale)

        l2_defer = _answers(review=0.95)
        l2_defer["_meta"] = {"decision_recommendation": "DEFER", "rationale_ja": "保留"}
        oracle2 = _Oracle(l15, l2_defer)
        gk2 = Gatekeeper(finalize_bundle(_safe_bundle()), oracle_fn=oracle2)
        dec2 = gk2.evaluate(self._request())
        self.assertEqual(dec2.action, "DEFER")
        self.assertIn("layer2_recommended_defer", dec2.reasons[0])

    def test_oracle_error_fail_closed(self) -> None:
        def broken(request: GateRequest, stage: str, questions: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
            raise RuntimeError("boom")

        gk = Gatekeeper(finalize_bundle(_safe_bundle()), oracle_fn=broken)
        dec = gk.evaluate(self._request())
        self.assertEqual(dec.action, "DEFER")
        self.assertIn("oracle_error", dec.reasons[0])

        gk2 = Gatekeeper(finalize_bundle(_safe_bundle()), oracle_fn=None)
        dec2 = gk2.evaluate(self._request())
        self.assertEqual(dec2.action, "DEFER")
        self.assertIn("oracle_fn_not_configured", dec2.reasons[0])

    def test_strict_privacy_boundaries(self) -> None:
        oracle = _Oracle()
        gk = Gatekeeper(finalize_bundle(_safe_bundle()), oracle_fn=oracle)
        # ローカルスクリーニング未実施 → fail-closed
        dec = gk.evaluate(self._request(privacy_mode="strict_privacy"))
        self.assertEqual(dec.action, "DEFER")
        self.assertTrue(dec.local_only)
        self.assertEqual(dec.confidential_transmissions, 0)
        self.assertEqual(oracle.calls, [])
        # 機密検出 → クラウド送信なし DEFER
        dec2 = gk.evaluate(self._request(
            privacy_mode="strict_privacy",
            metadata={"local_screening": {"performed": True, "ocr_ok": True, "e2b_ok": True, "e2b_confidential": True,
                                          "markers_found": False, "ocr_engine": "tesseract-5"}},
        ))
        self.assertEqual(dec2.action, "DEFER")
        self.assertIn("PRIVACY_CONFIDENTIAL_BLOCK", dec2.reasons[0])
        self.assertEqual(oracle.calls, [])
        # 非機密と確定 → クラウド判定へ（privacy 記録が残る）
        dec3 = gk.evaluate(self._request(
            privacy_mode="strict_privacy",
            metadata={"local_screening": {"performed": True, "ocr_ok": True, "e2b_ok": True, "e2b_confidential": False,
                                          "markers_found": False, "ocr_engine": "tesseract-5"}},
        ))
        self.assertEqual(dec3.action, "APPROVE")
        cert = dec3.certificate.to_dict()
        self.assertEqual(cert["privacy"]["mode"], "strict_privacy")
        self.assertEqual(cert["privacy"]["ocr_engine"], "tesseract-5")
        self.assertFalse(cert["privacy"]["local_only"])
        self.assertEqual(cert["privacy"]["confidential_external_transmissions"], 0)
        self.assertEqual(oracle.calls, ["L1.5"])
        # local_only: ローカル判定のみで返す
        oracle2 = _Oracle()
        gk2 = Gatekeeper(finalize_bundle(_safe_bundle()), oracle_fn=oracle2)
        dec4 = gk2.evaluate(self._request(
            privacy_mode="local_only",
            metadata={"local_screening": {"performed": True, "ocr_ok": True, "e2b_ok": True, "e2b_confidential": False,
                                          "markers_found": False, "local_decision": "REJECT",
                                          "reason": "local rule", "ocr_engine": "tesseract-5"}},
        ))
        self.assertEqual(dec4.action, "REJECT")
        self.assertTrue(dec4.local_only)
        self.assertEqual(oracle2.calls, [])

    def test_ood_and_demotion_updates_certificate(self) -> None:
        gk = Gatekeeper(finalize_bundle(_safe_bundle()), oracle_fn=_Oracle())
        state = gk.apply_demotion("beta_sprt_h1", "distribution shift")
        self.assertEqual(state.level, MaturityLevel.L1_SHADOW)
        dec = gk.evaluate(self._request())
        self.assertEqual(dec.action, "DEFER")
        self.assertEqual(dec.certificate.to_dict()["maturity"]["level"], "L1")


class TestLayer1GuardDirect(unittest.TestCase):
    """Layer 1 ルールエンジンの直接テスト。"""

    def test_sha256_blocklist_and_metadata_equals(self) -> None:
        import hashlib
        digest = hashlib.sha256(b"secretbytes").hexdigest()
        rules = [
            {"id": "HASH", "when": {"type": "sha256_in_blocklist", "values": [digest]},
             "action": "DEFER", "reason": "blocked hash", "priority": 1},
            {"id": "EQ", "when": {"type": "metadata_equals", "key": "doc_type", "value": "other"},
             "action": "REJECT", "reason": "ood", "priority": 2},
        ]
        guard = Layer1Guard(rules)
        from systemone_pathfinder.client import ContentPart
        req = GateRequest(case_id="c", parts=(ContentPart.image(b"secretbytes"),))
        res = guard.check(req)
        self.assertFalse(res.passed)
        self.assertEqual(res.action, "DEFER")
        self.assertEqual(res.rule_id, "HASH")
        req2 = GateRequest(case_id="c", metadata={"doc_type": "other"})
        res2 = guard.check(req2)
        self.assertEqual(res2.action, "REJECT")
        with self.assertRaises(ValueError):
            Layer1Guard([{"id": "bad", "when": {"type": "unknown"}, "action": "DEFER"}])
        with self.assertRaises(ValueError):
            Layer1Guard([{"id": "bad", "when": {"type": "contains_any"}, "action": "APPROVE"}])


if __name__ == "__main__":
    unittest.main()
