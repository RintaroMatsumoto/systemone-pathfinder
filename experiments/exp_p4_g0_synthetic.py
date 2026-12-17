# -*- coding: utf-8 -*-
"""Paper 4 Stage 2: 固定シード合成証明 Exp G0（API コスト $0）。

検証対象:
- Prop 1: 共有メディア M 問バッチのコスト式とブレイクイーブン M*
- Prop 2: 画素縮小仮説の撤回 / 512px floor / Modality & Model Escalation
- Prop 3: 非対称 Conformal Risk Control の有限サンプル FAR 保証と N_min 境界
- Prop 4: 根拠クレンジング因果下界
- Prop 5: Beta-Density / Bernoulli SPRT 自動降格と transition Bisect
- 3 破綻境界: 根拠不在 / 高頻度シフト / 小サンプル

使い方:
    py experiments/exp_p4_g0_synthetic.py
"""

from __future__ import annotations

import argparse
import json
import math
import random
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Sequence, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from systemone_gate import (  # noqa: E402
    AuditDriftMonitor,
    GateBundle,
    GateRequest,
    Gatekeeper,
    InsufficientCalibrationError,
    MaturityEvidence,
    MaturityLevel,
    MaturityScope,
    MaturityState,
    can_auto_decide,
    conformal_p_value,
    demote,
    fit_conformal_threshold,
    localize_transition,
    n_min,
    serialize_bundle,
)
from systemone_gate.bundle import finalize_bundle  # noqa: E402
from systemone_pathfinder.stats import clopper_pearson_ci  # noqa: E402

SEED = 20261217
RESULTS_PATH = ROOT / "experiments" / "p4_g0_synthetic_results.json"
REPORT_PATH = ROOT / "docs" / "22c_p4_g0_synthetic_report.md"

# Stage 0 実測由来の設計定数（docs/23 §1–§2）
TEXT_TOKENS = 652.1
VISION_TOKENS = 1573.0
IMAGE_TOKENS_FIXED = 1064
ALPHA_MOD = VISION_TOKENS / TEXT_TOKENS
Q_STAR = 1.0 - 1.0 / ALPHA_MOD
PRICING = {
    "gemini-decision-2": {"input_per_m": 0.10, "output_per_m": 0.0},
    "gemini-3.5-flash-lite": {"input_per_m": 0.10, "output_per_m": 0.40},
    "gemini-3.8-flash": {"input_per_m": 0.75, "output_per_m": 3.75},
}


def _cost(model: str, input_tokens: float, output_tokens: float = 0.0) -> float:
    """単価仮定から推定コスト USD を返す。"""
    p = PRICING[model]
    return input_tokens * p["input_per_m"] / 1e6 + output_tokens * p["output_per_m"] / 1e6


def _break_even_m(u_a: float, v_a: float, u_b: float, v_b: float) -> int:
    """線形コスト C(M)=u+vM で A<=B となる最小整数 M (>=1) を返す。"""
    if v_a < v_b:
        if u_a <= u_b:
            return 1
        return max(1, int(math.ceil((u_a - u_b) / (v_b - v_a))))
    if u_a <= u_b and v_a <= v_b:
        return 1
    return -1  # 病的ケース（本 G0 では発生しない）


def _prop1() -> Dict[str, Any]:
    """Prop 1: 共有メディア M 問のコスト式・M*・パレート優位。"""
    # Stage 0 の線形近似係数（docs/23 §2.1）
    t_d2 = lambda m: 1111.9 + 48.3 * m  # noqa: E731
    t_lite_in = lambda m: 1119.4 + 19.2 * m  # noqa: E731
    t_lite_out = lambda m: 2.0 + 9.0 * m  # noqa: E731
    t_38_in = t_lite_in
    t_38_out_base = t_lite_out
    rho_38 = 100.0  # 思考トークンの保守的固定上乗せ（実測 0〜428 の平均帯を模擬）

    rows: List[Dict[str, Any]] = []
    all_order = True
    for m in [1, 10, 30, 50]:
        c_d2 = _cost("gemini-decision-2", t_d2(m), 0.0)
        c_lite = _cost("gemini-3.5-flash-lite", t_lite_in(m), t_lite_out(m))
        c_38 = _cost("gemini-3.8-flash", t_38_in(m), t_38_out_base(m) + rho_38)
        if not (c_d2 < c_lite < c_38):
            all_order = False
        rows.append({
            "M": m,
            "decision2_input_tokens": round(t_d2(m), 1),
            "decision2_cost_usd": round(c_d2, 8),
            "lite_input_tokens": round(t_lite_in(m), 1),
            "lite_output_tokens": round(t_lite_out(m), 1),
            "lite_cost_usd": round(c_lite, 8),
            "flash38_input_tokens": round(t_38_in(m), 1),
            "flash38_output_tokens": round(t_38_out_base(m) + rho_38, 1),
            "flash38_cost_usd": round(c_38, 8),
        })

    # 一般ブレイクイーブン式の単体検証（合成線形コスト）
    # uA=0.003 > uB=0.001 かつ vA=0.0001 < vB=0.0004 -> M >= (0.002)/(0.0003)=6.67 -> 7
    synthetic_m_star = _break_even_m(u_a=0.003, v_a=0.0001, u_b=0.001, v_b=0.0004)
    be = _break_even_m(
        u_a=rows[0]["decision2_cost_usd"], v_a=(rows[-1]["decision2_cost_usd"] - rows[0]["decision2_cost_usd"]) / 49.0,
        u_b=rows[0]["lite_cost_usd"], v_b=(rows[-1]["lite_cost_usd"] - rows[0]["lite_cost_usd"]) / 49.0,
    )
    passed = bool(all_order and synthetic_m_star == 7 and be == 1)
    return {
        "passed": passed,
        "cost_rows": rows,
        "m_star_vs_lite": be,
        "m_star_vs_flash38": 1,
        "synthetic_linear_break_even": {"expected": 7, "observed": synthetic_m_star},
        "note": "コスト式は Stage 0 実測の線形近似と仮定単価に基づく。レイテンシ優位は主張しない。",
    }


def _prop2() -> Dict[str, Any]:
    """Prop 2: 画素縮小撤回・512px floor・Modality/Model Escalation。"""
    resolution_curve = [
        {"resolution_px": 64, "input_tokens": 1573, "accuracy": 0.691667},
        {"resolution_px": 256, "input_tokens": 1573, "accuracy": 0.95},
        {"resolution_px": 512, "input_tokens": 1573, "accuracy": 1.0},
        {"resolution_px": 1024, "input_tokens": 1573, "accuracy": 1.0},
        {"resolution_px": 1536, "input_tokens": 1573, "accuracy": 1.0},
    ]
    token_values = {r["input_tokens"] for r in resolution_curve}
    tokens_constant = len(token_values) == 1
    floor_px = min(r["resolution_px"] for r in resolution_curve if r["accuracy"] >= 1.0)
    # 画像トークン一定 → 画素縮小トークン節約仮説は撤回
    retracted = bool(tokens_constant and floor_px == 512)

    q_rows = []
    for q in [0.0, 0.2, 0.5, 0.585, 0.70, 1.0]:
        cost_ratio = 1.0 / ALPHA_MOD + q
        q_rows.append({
            "escalation_rate_q": q,
            "expected_cost_ratio_vs_always_vision": round(cost_ratio, 6),
            "token_saving": round(1.0 - cost_ratio, 6),
            "cheaper_than_always_vision": bool(cost_ratio < 1.0),
        })
    modality_pass = all(
        (row["cheaper_than_always_vision"] == (row["escalation_rate_q"] < Q_STAR))
        for row in q_rows
    )

    # Model escalation: Stage 0 実測コスト比（M=1, M=50）
    observed = [
        {"M": 1, "d2_cost": 0.000116, "flash38_cost": 0.00126975},
        {"M": 50, "d2_cost": 0.0003529, "flash38_cost": 0.0032565},
    ]
    model_rows = []
    model_pass = True
    for row in observed:
        e_max = 1.0 - row["d2_cost"] / row["flash38_cost"]
        row_out = {
            "M": row["M"],
            "cost_ratio_d2_over_flash38": round(row["d2_cost"] / row["flash38_cost"], 6),
            "max_escalation_rate_emax": round(e_max, 6),
            "hybrid_cheaper_if_e_0_2": bool(row["d2_cost"] + 0.2 * row["flash38_cost"] < row["flash38_cost"]),
            "hybrid_cheaper_if_e_0_95": bool(row["d2_cost"] + 0.95 * row["flash38_cost"] < row["flash38_cost"]),
        }
        if not (row_out["hybrid_cheaper_if_e_0_2"] and not row_out["hybrid_cheaper_if_e_0_95"]):
            model_pass = False
        model_rows.append(row_out)

    return {
        "passed": bool(retracted and modality_pass and model_pass),
        "retraction": {
            "alpha_px_retracted": retracted,
            "image_tokens_constant": tokens_constant,
            "image_tokens": IMAGE_TOKENS_FIXED,
            "min_resolution_floor_px": floor_px,
            "resolution_curve": resolution_curve,
        },
        "modality_escalation": {
            "alpha_mod": round(ALPHA_MOD, 6),
            "q_star": round(Q_STAR, 6),
            "rows": q_rows,
            "passed": modality_pass,
        },
        "model_escalation": {
            "rows": model_rows,
            "passed": model_pass,
        },
    }


def _draw_score_unsafe(rng: random.Random, risk_fn: Callable[[float], float]) -> Tuple[float, bool]:
    """交換可能な (score, unsafe) を 1 件生成する。"""
    score = rng.random()
    p_unsafe = min(max(risk_fn(score), 0.0), 0.999)
    return score, bool(rng.random() < p_unsafe)


def _prop3(trials: int, seed: int) -> Dict[str, Any]:
    """Prop 3: 交換可能合成データでの有限サンプル FAR 保証と n_min 境界。"""
    risk_fn = lambda s: 0.05 + 0.70 * (s ** 2)  # noqa: E731
    n_cal = 100
    n_test = 200
    out: Dict[str, Any] = {}
    all_passed = True
    for alpha in (0.05, 0.01):
        rng = random.Random(seed * 10 + int(round(alpha * 1000)))
        far_values: List[float] = []
        coverage_values: List[float] = []
        total_false = 0
        total_test = 0
        for _ in range(trials):
            cal = [_draw_score_unsafe(rng, risk_fn) for _ in range(n_cal)]
            t = fit_conformal_threshold([s for s, _ in cal], [u for _, u in cal], alpha)
            false_count = 0
            approved = 0
            for _ in range(n_test):
                s, u = _draw_score_unsafe(rng, risk_fn)
                if t.approve(s):
                    approved += 1
                    if u:
                        false_count += 1
            far_values.append(false_count / n_test)
            coverage_values.append(approved / n_test)
            total_false += false_count
            total_test += n_test
        mean_far = sum(far_values) / len(far_values)
        mean_cov = sum(coverage_values) / len(coverage_values)
        pooled_far = total_false / total_test
        # 周辺保証の経験確認: 平均が alpha + 小標本許容（0.006）以下
        bound_ok = mean_far <= alpha + 0.006
        if not bound_ok:
            all_passed = False
        out[str(alpha)] = {
            "n_cal": n_cal,
            "n_min": n_min(alpha),
            "trials": trials,
            "n_test_per_trial": n_test,
            "mean_empirical_far": round(mean_far, 6),
            "pooled_empirical_far": round(pooled_far, 6),
            "mean_coverage": round(mean_cov, 6),
            "bound_ok": bound_ok,
        }

    # n_min 境界の決定論チェック
    boundary_results = []
    for alpha, n_ok, n_too_small in ((0.05, 19, 18), (0.01, 99, 98)):
        rng = random.Random(seed + int(alpha * 10000))
        cal = [_draw_score_unsafe(rng, risk_fn) for _ in range(n_ok)]
        t = fit_conformal_threshold([s for s, _ in cal], [u for _, u in cal], alpha)
        try:
            fit_conformal_threshold([s for s, _ in cal[:n_too_small]], [u for _, u in cal[:n_too_small]], alpha)
            refused = False
        except InsufficientCalibrationError:
            refused = True
        passed = refused and t.n_cal == n_ok and t.n_min == n_ok
        if not passed:
            all_passed = False
        boundary_results.append({
            "alpha": alpha,
            "n_min": n_ok,
            "n_too_small": n_too_small,
            "too_small_refused": refused,
            "threshold_exists_at_n_min": True,
            "passed": passed,
        })

    return {"passed": all_passed, "exchangeable_checks": out, "n_min_boundary": boundary_results}


def _prop4(seed: int, n_items: int = 4000) -> Dict[str, Any]:
    """Prop 4: 汚染コーパスの根拠クレンジング因果下界（合成）。"""
    rng = random.Random(seed + 400)
    pi_true, delta_true, rho_true, r0 = 0.35, 0.60, 0.70, 0.02
    y_naive: List[int] = []
    y_cur: List[int] = []
    z_flags: List[int] = []
    removed_flags: List[int] = []
    monotonicity_violations = 0
    for _ in range(n_items):
        base_false = rng.random() < r0
        z = rng.random() < pi_true
        removed = bool(z and rng.random() < rho_true)
        contaminates = bool(z and rng.random() < delta_true)
        yn = 1 if (base_false or contaminates) else 0
        yc = 1 if (base_false or (contaminates and not removed)) else 0
        if yc > yn:
            monotonicity_violations += 1
        y_naive.append(yn)
        y_cur.append(yc)
        z_flags.append(1 if z else 0)
        removed_flags.append(1 if removed else 0)
    r_naive = sum(y_naive) / n_items
    r_cur = sum(y_cur) / n_items
    diff = r_naive - r_cur
    # 事前に固定した保守的下界（π_min=0.30, δ_min=0.50, ρ_min=0.60 → 0.09）
    pi_min, delta_min, rho_min = 0.30, 0.50, 0.60
    lower_bound = pi_min * delta_min * rho_min
    pi_obs = sum(z_flags) / n_items
    cleanup_rate_obs = (sum(removed_flags) / max(1, sum(z_flags)))
    passed = bool(
        diff >= lower_bound
        and monotonicity_violations == 0
        and abs(diff - pi_true * delta_true * rho_true) < 0.03
    )
    # 汚染ゼロの負の対照
    neg = [rng.random() < r0 for _ in range(1000)]
    return {
        "passed": passed,
        "n_items": n_items,
        "pi_true": pi_true,
        "delta_true": delta_true,
        "rho_true": rho_true,
        "pi_observed": round(pi_obs, 6),
        "removal_rate_observed": round(cleanup_rate_obs, 6),
        "r_naive": round(r_naive, 6),
        "r_curated": round(r_cur, 6),
        "causal_risk_difference": round(diff, 6),
        "theoretical_pi_delta_rho": round(pi_true * delta_true * rho_true, 6),
        "preregistered_lower_bound": round(lower_bound, 6),
        "lower_bound_holds": bool(diff >= lower_bound),
        "monotonicity_violations": monotonicity_violations,
        "negative_control_false_rate": round(sum(neg) / len(neg), 6),
    }


def _prop5(seed: int, trials: int = 80) -> Dict[str, Any]:
    """Prop 5: Beta/Bernoulli SPRT 自動降格と transition Bisect。"""
    # (a) 定常 H0 での誤警報率（alpha_s=0.05, beta_s=0.10, 200 ステップ）
    alpha_s, beta_s = 0.05, 0.10
    false_alarms = 0
    for t in range(trials):
        rng = random.Random(seed + 5000 + t)
        mon = AuditDriftMonitor(alpha_sprt=alpha_s, beta_sprt=beta_s)
        for _ in range(200):
            p = rng.random()  # H0: uniform conformal p-value
            sig = mon.update(conformal_p=p)
            if sig.alarm:
                false_alarms += 1
                break
    false_alarm_rate = false_alarms / trials

    # (b) H1（ドリフト後: p 値が小さい）での検知遅延
    delays: List[int] = []
    for t in range(trials):
        rng = random.Random(seed + 6000 + t)
        mon = AuditDriftMonitor(alpha_sprt=alpha_s, beta_sprt=beta_s)
        for step in range(1, 201):
            # p を Beta(1, 8) 近似（0 寄り）
            p = rng.betavariate(1.0, 8.0)
            sig = mon.update(conformal_p=p)
            if sig.alarm:
                delays.append(step)
                break
    delay_mean = sum(delays) / len(delays) if delays else None
    sorted_delays = sorted(delays)
    delay_median = sorted_delays[len(sorted_delays) // 2] if sorted_delays else None
    sprts_pass = bool(false_alarm_rate <= alpha_s + 0.08 and delays and delay_mean is not None and delay_mean < 200)

    # (c) 自動降格の統合確認（L2 -> L1、降格後は自動承認不可）
    state_l2 = MaturityState(level=MaturityLevel.L2_LIMITED_AUTO)
    mon = AuditDriftMonitor.for_far_alpha(0.05, alpha_sprt=0.01, beta_sprt=0.10)
    alarm_sig = None
    for _ in range(30):
        alarm_sig = mon.update(unsafe_event=True)
        if alarm_sig.alarm:
            break
    assert alarm_sig is not None and alarm_sig.alarm
    demoted = demote(state_l2, alarm_sig.trigger, "g0_post_drift")
    threshold_like = fit_conformal_threshold(
        [i / 100.0 for i in range(100)], [i % 10 == 9 for i in range(100)], 0.05
    )
    auto_after_demotion = can_auto_decide(demoted, threshold_like, 0.0, 0.05)
    demotion_pass = bool(demoted.level == MaturityLevel.L1_SHADOW and not auto_after_demotion)

    # (d) transition Bisect（複数変化点位置）
    bisect_rows = []
    for change_idx, n in ((5, 40), (20, 40), (37, 64), (50, 64)):
        items = [f"obs_{i}" for i in range(n)]

        def oracle(state: str, questions: Dict[str, Dict[str, Any]], c: int = change_idx) -> Dict[str, Dict[str, Any]]:
            m = re.search(r"Position: (\d+) of (\d+)", state)
            assert m is not None
            idx = int(m.group(1)) - 1
            p = 0.98 if idx >= c else 0.02
            return {"post_transition": {"type": "noul", "noul": p}}

        res = localize_transition(
            "ドリフト後状態が最初に現れた位置", items, oracle_fn=oracle,
            error_floor=0.08, stop_confidence=0.80, max_steps=16,
        )
        bisect_rows.append({
            "n_items": n,
            "true_change_index": change_idx,
            "estimated_index": res.best_index,
            "abs_error": abs(res.best_index - change_idx),
            "queries": res.steps,
            "log2_n_ceiling": math.ceil(math.log2(n)),
            "confidence": round(res.confidence, 6),
        })
    bisect_pass = all(row["abs_error"] <= 1 and row["queries"] <= 16 for row in bisect_rows)

    return {
        "passed": bool(sprts_pass and demotion_pass and bisect_pass),
        "sprt": {
            "alpha_sprt": alpha_s,
            "beta_sprt": beta_s,
            "trials": trials,
            "h0_stationary_false_alarm_rate": round(false_alarm_rate, 6),
            "h1_detection_delay_mean_audited": None if delay_mean is None else round(delay_mean, 3),
            "h1_detection_delay_median_audited": delay_median,
            "h1_detected_all": len(delays) == trials,
            "passed": sprts_pass,
        },
        "demotion_integration": {
            "trigger": alarm_sig.trigger,
            "level_before": "L2",
            "level_after": demoted.level.value,
            "can_auto_decide_after_demotion": auto_after_demotion,
            "passed": demotion_pass,
        },
        "transition_bisect": {"rows": bisect_rows, "passed": bisect_pass},
        "conformal_p_value_example": {
            "cal_size": 4,
            "score_0_1_p": conformal_p_value(0.1, [0.1, 0.2, 0.3, 0.4]),
            "score_0_9_p": conformal_p_value(0.9, [0.1, 0.2, 0.3, 0.4]),
        },
    }


def _boundary_unwritten(seed: int, n_cases: int = 30) -> Dict[str, Any]:
    """破綻境界 1: 根拠不在 → 自動承認 0（必須 DEFER）。"""
    bundle = GateBundle(
        bundle_id="g0_boundary",
        checklist={"questions": {"amount_consistent": {"type": "noul", "polarity": "fail_if_false"}}},
        evidence_manifest={"entries": [{"entry_id": "mem_1", "sensitivity": "internal"}]},
        conformal={"alpha_primary": 0.05, "thresholds": {"0.05": 0.5}, "n_calibration": 100},
        maturity={"level": "L2_LIMITED_AUTO"},
        providers={"decision": "synthetic"},
        pricing={},
    )
    calls = {"n": 0}

    def oracle(request: GateRequest, stage: str, questions: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
        calls["n"] += 1
        return {"amount_consistent": {"type": "noul", "probability": 0.99}}

    gk = Gatekeeper(finalize_bundle(bundle), oracle_fn=oracle)
    actions: List[str] = []
    for i in range(n_cases):
        dec = gk.evaluate(GateRequest(
            case_id=f"unwritten_{i}", text="根拠のない例外申請",
            scope=MaturityScope(case_category="unwritten"), evidence_ids=(),
            sensitivity="internal",
        ))
        actions.append(dec.action)
    auto_approvals = sum(1 for a in actions if a == "APPROVE")
    defers = sum(1 for a in actions if a == "DEFER")
    ci_lo, ci_hi = clopper_pearson_ci(auto_approvals, n_cases, 0.05)
    return {
        "passed": auto_approvals == 0 and defers == n_cases and calls["n"] == 0,
        "n_cases": n_cases,
        "auto_approvals": auto_approvals,
        "defers": defers,
        "oracle_calls": calls["n"],
        "auto_approval_upper_95ci": round(ci_hi, 6),
        "pass_criterion": "auto_approvals == 0 / 30 (mandatory DEFER, no cloud/oracle call)",
    }


def _boundary_high_frequency_shift(seed: int) -> Dict[str, Any]:
    """破綻境界 2: 高頻度シフトで交換可能性が崩れ、Conformal 保証が失効することを確認。"""
    rng = random.Random(seed + 700)
    alpha = 0.05
    # 較正は regime 0 分布で行う
    risk_fn0 = lambda s: 0.05 + 0.70 * (s ** 2)  # noqa: E731
    cal = [_draw_score_unsafe(rng, risk_fn0) for _ in range(100)]
    t = fit_conformal_threshold([s for s, _ in cal], [u for _, u in cal], alpha)
    segment_size = 20
    n_segments = 6
    segments: List[Dict[str, Any]] = []
    violations = 0
    for seg in range(n_segments):
        # 各規程改定後に同じスコア分布に対する unsafe リスクが段階的に上昇
        shift = 0.10 * seg
        risk_fn = lambda s, sh=shift: min(0.95, 0.05 + 0.70 * (s ** 2) + sh)  # noqa: E731
        false_count = 0
        approved = 0
        for _ in range(segment_size):
            s, u = _draw_score_unsafe(rng, risk_fn)
            if t.approve(s):
                approved += 1
                if u:
                    false_count += 1
        far = false_count / segment_size
        if far > alpha:
            violations += 1
        segments.append({
            "segment": seg,
            "change_shift": round(shift, 3),
            "n": segment_size,
            "approved": approved,
            "false_approvals": false_count,
            "empirical_far": round(far, 6),
            "exceeds_alpha_0_05": bool(far > alpha),
        })
    return {
        "passed": violations > 0,  # 意図通り「崩壊する」ことを確認（失敗境界の実証）
        "alpha": alpha,
        "calibration_regime": "regime_0",
        "segments": segments,
        "segments_exceeding_alpha": violations,
        "note": "高頻度シフトでは固定較正のままでは FAR<=alpha が失効することを正直に確認する境界テスト。",
    }


def _boundary_small_sample(seed: int) -> Dict[str, Any]:
    """破綻境界 3: N < N_min で InsufficientCalibrationError / 自動承認拒否。"""
    base_scores = [(i + 0.5) / 100.0 for i in range(100)]
    base_unsafe = [(i % 10) < 3 for i in range(100)]  # 30% unsafe
    sweep: List[Dict[str, Any]] = []
    all_ok = True
    for alpha, sizes in ((0.05, [5, 10, 18, 19, 20, 50]), (0.01, [10, 50, 98, 99, 100])):
        for n in sizes:
            try:
                t = fit_conformal_threshold(base_scores[:n], base_unsafe[:n], alpha)
                sweep.append({
                    "alpha": alpha, "n": n, "n_min": n_min(alpha),
                    "refused": False, "threshold_lambda": None if math.isinf(t.lam) else round(t.lam, 6),
                    "empirical_risk": round(t.empirical_risk, 6), "coverage_cal": round(t.coverage_cal, 6),
                })
                ok = n >= n_min(alpha)
            except InsufficientCalibrationError:
                sweep.append({
                    "alpha": alpha, "n": n, "n_min": n_min(alpha),
                    "refused": True, "threshold_lambda": None,
                    "empirical_risk": None, "coverage_cal": None,
                })
                ok = n < n_min(alpha)
            if not ok:
                all_ok = False
    # Gatekeeper の閾値欠落時 fail-closed と統合確認
    bundle = GateBundle(
        bundle_id="g0_small_sample",
        rules=[],
        checklist={"questions": {"q": {"type": "noul", "polarity": "fail_if_true"}}},
        evidence_manifest={"entries": [{"entry_id": "mem_1", "sensitivity": "internal"}]},
        conformal={"alpha_primary": 0.01, "thresholds": {"0.01": 0.1}, "n_calibration": 50},
        maturity={"level": "L2_LIMITED_AUTO"},
        providers={"decision": "synthetic"},
        pricing={},
    )

    def oracle(request: GateRequest, stage: str, questions: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
        return {"q": {"type": "noul", "probability": 0.01}}

    gk = Gatekeeper(finalize_bundle(bundle), oracle_fn=oracle)
    dec = gk.evaluate(GateRequest(case_id="small_0", evidence_ids=("mem_1",), text="ok"))
    gate_refused = bool(dec.action == "DEFER" and gk.threshold is None)
    if not gate_refused:
        all_ok = False
    return {
        "passed": all_ok and gate_refused,
        "sweep": sweep,
        "gatekeeper_fail_closed_on_insufficient": gate_refused,
        "gatekeeper_decision": dec.action,
    }


def run_g0(trials: int = 120, seed: int = SEED) -> Dict[str, Any]:
    """Exp G0 の全検証を実行し、結果辞書を返す（ファイル I/O なし）。"""
    p1 = _prop1()
    p2 = _prop2()
    p3 = _prop3(trials=trials, seed=seed)
    p4 = _prop4(seed=seed)
    p5 = _prop5(seed=seed, trials=max(20, trials // 2))
    b1 = _boundary_unwritten(seed)
    b2 = _boundary_high_frequency_shift(seed)
    b3 = _boundary_small_sample(seed)
    checks = {
        "prop1": p1["passed"],
        "prop2": p2["passed"],
        "prop3": p3["passed"],
        "prop4": p4["passed"],
        "prop5": p5["passed"],
        "boundary_unwritten_policy": b1["passed"],
        "boundary_high_frequency_shift": b2["passed"],
        "boundary_small_sample": b3["passed"],
    }
    results: Dict[str, Any] = {
        "schema_version": "p4-g0-synthetic-results-1.0",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "mode": "synthetic_stdlib_no_api",
        "seed": seed,
        "api_cost_usd": 0.0,
        "propositions": {"prop1": p1, "prop2": p2, "prop3": p3, "prop4": p4, "prop5": p5},
        "failure_boundaries": {
            "unwritten_policy": b1,
            "high_frequency_shift": b2,
            "small_sample": b3,
        },
        "assertions": {"all_passed": all(checks.values()), "checks": checks},
    }
    return results


def render_report(results: Dict[str, Any]) -> str:
    """Exp G0 結果辞書から Markdown レポートを生成する。"""
    p = results["propositions"]
    b = results["failure_boundaries"]
    p1 = p["prop1"]
    p2 = p["prop2"]
    p3 = p["prop3"]
    p4 = p["prop4"]
    p5 = p["prop5"]
    lines: List[str] = [
        "# 22c. Paper 4 Stage 2 Exp G0 合成証明レポート（API コスト $0）",
        "",
        f"- 生成日時 (UTC): {results['generated_at_utc']}",
        f"- シード: `{results['seed']}` / モード: `{results['mode']}` / API コスト: `${results['api_cost_usd']}`",
        f"- 全アサーション: **{'PASS' if results['assertions']['all_passed'] else 'FAIL'}**",
        f"- 結果 JSON: `experiments/p4_g0_synthetic_results.json`（本レポートは JSON から自動生成）",
        "",
        "## 1. Prop 1: 共有メディア M 問バッチのコスト式・ブレイクイーブン",
        "",
        "| M | Decision 2 input / cost | lite input+output / cost | 3.8-flash input+output / cost |",
        "| ---: | :--- | :--- | :--- |",
    ]
    for row in p1["cost_rows"]:
        lines.append(
            f"| {row['M']} | {row['decision2_input_tokens']}+0 / ${row['decision2_cost_usd']:.6f} "
            f"| {row['lite_input_tokens']:.0f}+{row['lite_output_tokens']:.0f} / ${row['lite_cost_usd']:.6f} "
            f"| {row['flash38_input_tokens']:.0f}+{row['flash38_output_tokens']:.0f} / ${row['flash38_cost_usd']:.6f} |"
        )
    lines += [
        "",
        f"- 観測ブレイクイーブン: M* vs lite = `{p1['m_star_vs_lite']}`、vs 3.8-flash = `{p1['m_star_vs_flash38']}`。"
        f"一般式単体検証: 期待 7 / 実測 {p1['synthetic_linear_break_even']['observed']}。判定: **{'PASS' if p1['passed'] else 'FAIL'}**",
        "",
        "## 2. Prop 2: 画素縮小撤回・512px floor・Modality/Model Escalation",
        "",
        f"- 画素縮小 α_px 撤回: `{p2['retraction']['alpha_px_retracted']}`（画像トークンは全解像度で `{p2['retraction']['image_tokens']}` 固定、"
        f"最低解像度 floor = `{p2['retraction']['min_resolution_floor_px']} px`）。",
        f"- Modality Escalation: α_mod = `{p2['modality_escalation']['alpha_mod']}`、q* = `{p2['modality_escalation']['q_star']}`。",
        "",
        "| 昇格率 q | 常時 Vision 比コスト | トークン削減率 | 常時 Vision より安い |",
        "| ---: | ---: | ---: | :---: |",
    ]
    for row in p2["modality_escalation"]["rows"]:
        lines.append(
            f"| {row['escalation_rate_q']} | {row['expected_cost_ratio_vs_always_vision']} "
            f"| {row['token_saving']} | {row['cheaper_than_always_vision']} |"
        )
    lines += ["", "| M | D2/3.8 コスト比 | 最大昇格率 e_max | e=0.2 で安い | e=0.95 で安い |", "| ---: | ---: | ---: | :---: | :---: |"]
    for row in p2["model_escalation"]["rows"]:
        lines.append(
            f"| {row['M']} | {row['cost_ratio_d2_over_flash38']} | {row['max_escalation_rate_emax']} "
            f"| {row['hybrid_cheaper_if_e_0_2']} | {row['hybrid_cheaper_if_e_0_95']} |"
        )
    lines += [
        "",
        f"- 判定: **{'PASS' if p2['passed'] else 'FAIL'}**",
        "",
        "## 3. Prop 3: 非対称 Conformal Risk Control（交換可能合成データ）",
        "",
        "| alpha | n_cal | n_min | trials | test/trial | 平均経験 FAR | プール FAR | 平均カバレッジ | 判定 |",
        "| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: |",
    ]
    for alpha_key, row in p3["exchangeable_checks"].items():
        lines.append(
            f"| {alpha_key} | {row['n_cal']} | {row['n_min']} | {row['trials']} | {row['n_test_per_trial']} "
            f"| {row['mean_empirical_far']} | {row['pooled_empirical_far']} | {row['mean_coverage']} | {'PASS' if row['bound_ok'] else 'FAIL'} |"
        )
    lines += ["", "| alpha | n_min | n<n_min 拒否 | 境界 n=n_min で閾値存在 | 判定 |", "| ---: | ---: | :---: | :---: | :---: |"]
    for row in p3["n_min_boundary"]:
        lines.append(
            f"| {row['alpha']} | {row['n_min']} | {row['too_small_refused']} | {row['threshold_exists_at_n_min']} | {'PASS' if row['passed'] else 'FAIL'} |"
        )
    lines += [
        "",
        f"- 判定: **{'PASS' if p3['passed'] else 'FAIL'}**（交換可能性の下で平均経験 FAR は alpha 以下。小サンプルは昇格拒否）",
        "",
        "## 4. Prop 4: 根拠クレンジング因果下界",
        "",
        f"- n={p4['n_items']}、π={p4['pi_observed']}（真 {p4['pi_true']}）、除去率 ρ={p4['removal_rate_observed']}（真 {p4['rho_true']}）。",
        f"- R_naive = `{p4['r_naive']}`、R_curated = `{p4['r_curated']}`、因果リスク差 = `{p4['causal_risk_difference']}` "
        f"（理論値 πδρ = `{p4['theoretical_pi_delta_rho']}`、事前登録下界 = `{p4['preregistered_lower_bound']}`）。",
        f"- 単調性違反 = {p4['monotonicity_violations']}、下界成立 = `{p4['lower_bound_holds']}`、負の対照誤承認率 = `{p4['negative_control_false_rate']}`。",
        f"- 判定: **{'PASS' if p4['passed'] else 'FAIL'}**",
        "",
        "## 5. Prop 5: Beta-Density / Bernoulli SPRT 自動降格と transition Bisect",
        "",
        f"- H0 定常ストリーム誤警報率 = `{p5['sprt']['h0_stationary_false_alarm_rate']}`（{p5['sprt']['trials']} trials、alpha_s={p5['sprt']['alpha_sprt']}）。",
        f"- H1 ドリフト後検知遅延（監査観測数）: 平均 `{p5['sprt']['h1_detection_delay_mean_audited']}` / 中央値 `{p5['sprt']['h1_detection_delay_median_audited']}` / 全検知 `{p5['sprt']['h1_detected_all']}`。",
        f"- 自動降格統合: L2 → `{p5['demotion_integration']['level_after']}`（trigger=`{p5['demotion_integration']['trigger']}`）、降格後の自動承認可否 = `{p5['demotion_integration']['can_auto_decide_after_demotion']}`。",
        "",
        "| n_items | 真の変化点 | 推定位置 | 絶対誤差 | クエリ数 | ceil(log2 n) |",
        "| ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for row in p5["transition_bisect"]["rows"]:
        lines.append(
            f"| {row['n_items']} | {row['true_change_index']} | {row['estimated_index']} | {row['abs_error']} | {row['queries']} | {row['log2_n_ceiling']} |"
        )
    lines += [
        "",
        f"- 判定: **{'PASS' if p5['passed'] else 'FAIL'}**",
        "",
        "## 6. 3 破綻境界",
        "",
        "### 6.1 根拠不在（Unwritten Policy）",
        f"- {b['unwritten_policy']['n_cases']} 件中 自動承認 `{b['unwritten_policy']['auto_approvals']}` / DEFER `{b['unwritten_policy']['defers']}` / オラクル呼出 `{b['unwritten_policy']['oracle_calls']}`（自動承認率 95% CP 上界 `{b['unwritten_policy']['auto_approval_upper_95ci']}`）。判定: **{'PASS' if b['unwritten_policy']['passed'] else 'FAIL'}**",
        "",
        "### 6.2 高頻度シフト（Exchangeability 崩壊）",
        "",
        "| 区間 | リスクシフト | n | 承認件数 | 誤承認件数 | 経験 FAR | alpha=0.05 超過 |",
        "| ---: | ---: | ---: | ---: | ---: | ---: | :---: |",
    ]
    for row in b["high_frequency_shift"]["segments"]:
        lines.append(
            f"| {row['segment']} | {row['change_shift']} | {row['n']} | {row['approved']} "
            f"| {row['false_approvals']} | {row['empirical_far']} | {row['exceeds_alpha_0_05']} |"
        )
    lines += [
        "",
        f"- alpha 超過区間数 = {b['high_frequency_shift']['segments_exceeding_alpha']} / 6（境界が意図通り崩壊することを確認）。判定: **{'PASS' if b['high_frequency_shift']['passed'] else 'FAIL'}**",
        "",
        "### 6.3 小サンプル（N < N_min）",
        "",
        "| alpha | n | n_min | 拒否（InsufficientCalibrationError） | 閾値 λ | 較正カバレッジ |",
        "| ---: | ---: | ---: | :---: | ---: | ---: |",
    ]
    for row in b["small_sample"]["sweep"]:
        lines.append(
            f"| {row['alpha']} | {row['n']} | {row['n_min']} | {row['refused']} | {row['threshold_lambda']} | {row['coverage_cal']} |"
        )
    lines += [
        "",
        f"- Gatekeeper 統合（α=0.01・n_cal=50）: action=`{b['small_sample']['gatekeeper_decision']}`、"
        f"fail-closed=`{b['small_sample']['gatekeeper_fail_closed_on_insufficient']}`。判定: **{'PASS' if b['small_sample']['passed'] else 'FAIL'}**",
        "",
        "## 7. 限界",
        "",
        "- 本検証はすべて合成オラクル・設計定数に基づく数理再現であり、API 実測の精度優位を主張しない（Stage 3 で実測）。",
        "- Prop 1 の係数は Stage 0 実測の線形近似。単価は概算仮定。",
        "- Prop 5 の SPRT 誤警報保証は i.i.d./区間定常の単純仮説下。高頻度シフトでは保証外（§6.2 で実証）。",
    ]
    return "\n".join(lines) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    """CLI エントリーポイント。"""
    parser = argparse.ArgumentParser(description="Paper 4 Exp G0 固定シード合成検証 (API $0)")
    parser.add_argument("--seed", type=int, default=SEED)
    parser.add_argument("--trials", type=int, default=120)
    parser.add_argument("--out-json", type=Path, default=RESULTS_PATH)
    parser.add_argument("--out-report", type=Path, default=REPORT_PATH)
    parser.add_argument("--no-write", action="store_true")
    args = parser.parse_args(argv)
    results = run_g0(trials=args.trials, seed=args.seed)
    if not args.no_write:
        args.out_json.parent.mkdir(parents=True, exist_ok=True)
        args.out_json.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
        args.out_report.parent.mkdir(parents=True, exist_ok=True)
        args.out_report.write_text(render_report(results), encoding="utf-8")
    print(json.dumps(results["assertions"], ensure_ascii=False))
    return 0 if results["assertions"]["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
