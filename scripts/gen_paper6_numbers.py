#!/usr/bin/env python3
"""Paper 6 の一次 JSON から LaTeX 用マクロ・表本体を生成する（数値 100% 突合・向き自動検証付き）。

入力:
  experiments/p6_leak_check_results.json
  experiments/p6_stage0_pilot_results.json
  experiments/p6_m0_synthetic_results.json
  experiments/p6_m1_screenshot_results.json
  experiments/p6_m2_video_results.json
  experiments/p6_m3_transition_results.json
  experiments/p6_m4_purge_boundary_results.json
  experiments/p6_stage3_stats_summary.json
  experiments/p6_stage3_api_usage.json
  experiments/p6_stage3_repeated_latency_results.json
出力: paper/paper6_results.tex
使い方: py scripts/gen_paper6_numbers.py
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
EXP = ROOT / "experiments"
OUT = ROOT / "paper" / "paper6_results.tex"


def _load(name: str) -> Dict[str, Any]:
    p = EXP / name
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except json.JSONDecodeError:
        return {}


def _pct(v: Optional[float], digits: int = 1) -> str:
    if v is None:
        return "n/a"
    return f"{100.0 * float(v):.{digits}f}\\%"


def _num(v: Any, digits: int = 3) -> str:
    if v is None:
        return "n/a"
    try:
        return f"{float(v):.{digits}f}"
    except (TypeError, ValueError):
        return "n/a"


def _int(v: Any) -> str:
    if v is None:
        return "n/a"
    try:
        return str(int(v))
    except (TypeError, ValueError):
        return str(v)


def _ci_pct(ci: Any) -> str:
    if not isinstance(ci, (list, tuple)) or len(ci) != 2:
        return "[n/a, n/a]"
    return f"[{_pct(ci[0])}, {_pct(ci[1])}]"


def _pval(p: Any) -> str:
    if p is None:
        return "n/a"
    try:
        x = float(p)
    except (TypeError, ValueError):
        return str(p)
    if x < 1e-4:
        mant, exp = f"{x:.1e}".split("e")
        return f"{mant} \\times 10^{{{int(exp)}}}"
    return f"{x:.4f}"


def _latex_escape(text: str) -> str:
    return (
        str(text)
        .replace("\\", "\\textbackslash{}")
        .replace("_", "\\_")
        .replace("%", "\\%")
        .replace("&", "\\&")
        .replace("#", "\\#")
    )


def _bool(v: Any) -> str:
    return "true" if bool(v) else "false"


def main() -> None:
    leak = _load("p6_leak_check_results.json")
    stage0 = _load("p6_stage0_pilot_results.json")
    m0 = _load("p6_m0_synthetic_results.json")
    m1 = _load("p6_m1_screenshot_results.json")
    m2 = _load("p6_m2_video_results.json")
    m3 = _load("p6_m3_transition_results.json")
    m4 = _load("p6_m4_purge_boundary_results.json")
    stats = _load("p6_stage3_stats_summary.json")
    usage = _load("p6_stage3_api_usage.json")
    lat = _load("p6_stage3_repeated_latency_results.json")

    m1c = m1.get("conditions", {}) if m1 else {}
    m2c = m2.get("conditions", {}) if m2 else {}
    m3m = m3.get("methods", {}) if m3 else {}
    det = stats.get("confirmatory_details", {}) if stats else {}
    holm = stats.get("primary_confirmatory_holm", {}) if stats else {}
    verdicts = stats.get("verdicts", {}) if stats else {}

    # ---------- 向き自動検証（反転バグの構造的禁止） ----------
    if m1 and stats:
        c1 = det.get("C1", {})
        a_hits = int(c1.get("a_hits", -1))
        b_hits = int(c1.get("b_hits", -1))
        if c1.get("a_condition") != "proposed_sleep_memory" or c1.get("b_condition") != "append_only":
            raise AssertionError("C1 condition labels are not Proposed vs Append-Only")
        if int(m1c.get("proposed_sleep_memory", {}).get("hits", -2)) != a_hits:
            raise AssertionError("C1 a_hits does not match proposed_sleep_memory hits")
        if int(m1c.get("append_only", {}).get("hits", -2)) != b_hits:
            raise AssertionError("C1 b_hits does not match append_only hits")
    if m2 and stats:
        c2 = det.get("C2", {})
        if c2.get("a_condition") != "proposed_keyframe_triage" or c2.get("b_condition") != "uniform_frames":
            raise AssertionError("C2 condition labels are not Proposed vs Uniform Frames")
        a_hits = int(c2.get("a_hits", -1))
        b_hits = int(c2.get("b_hits", -1))
        if int(m2c.get("proposed_keyframe_triage", {}).get("hits", -2)) != a_hits:
            raise AssertionError("C2 a_hits does not match proposed_keyframe_triage hits")
        if int(m2c.get("uniform_frames", {}).get("hits", -2)) != b_hits:
            raise AssertionError("C2 b_hits does not match uniform_frames hits")
    if m3 and stats:
        c3 = det.get("C3", {})
        if c3.get("a_condition") != "single_votes1" or c3.get("b_condition") != "votes3_symmetric":
            raise AssertionError("C3 condition labels are not single_votes1 vs votes3_symmetric")
    if m4 and stats:
        c4 = det.get("C4", {})
        if c4.get("a_condition") != "complete_derived_from_dag_purge" or c4.get("b_condition") != "naive_shallow_delete":
            raise AssertionError("C4 condition labels are not complete purge vs naive shallow delete")
        if int(c4.get("a_hits", -1)) != int(m4.get("dag_purge", {}).get("complete_success_hits", -2)):
            raise AssertionError("C4 a_hits does not match DAG complete purge hits")
        if int(c4.get("b_hits", -1)) != int(m4.get("dag_purge", {}).get("naive_shallow_success_hits", -2)):
            raise AssertionError("C4 b_hits does not match naive shallow success hits")

    def verdict(key: str) -> str:
        return "supported" if verdicts.get(key) else "not supported"

    macros: List[str] = [
        "% Auto-generated by scripts/gen_paper6_numbers.py from primary JSON. Do not edit by hand.",
        "\\newcommand{\\PsixLeakOverlap}{" + _int(leak.get("sha256_overlap_count")) + "}",
        "\\newcommand{\\PsixDevTestOverlap}{" + _int(leak.get("dev_vs_test_overlap_count")) + "}",
        "\\newcommand{\\PsixStimulusLeaks}{" + _int(leak.get("stimulus_leak_violation_count")) + "}",
        "\\newcommand{\\PsixLeakPassed}{" + _bool(leak.get("passed")) + "}",
        "\\newcommand{\\PsixTotalCalls}{" + _int(usage.get("api_calls")) + "}",
        "\\newcommand{\\PsixCacheHits}{" + _int(usage.get("cache_hits")) + "}",
        "\\newcommand{\\PsixTotalInTokens}{" + _int(usage.get("input_tokens")) + "}",
        "\\newcommand{\\PsixTotalOutTokens}{" + _int(usage.get("output_tokens")) + "}",
        "\\newcommand{\\PsixTotalCost}{" + _num(usage.get("estimated_cost_usd"), 4) + "}",
        "\\newcommand{\\PsixErrors}{" + _int(usage.get("errors_count")) + "}",
        "\\newcommand{\\PsixBudgetCap}{" + _num(usage.get("budget_cap_usd", 5.0), 2) + "}",
        "\\newcommand{\\PsixWithinBudget}{" + _bool(usage.get("within_budget")) + "}",
    ]

    # Stage 0
    g0 = stage0.get("go_no_go", {}) if stage0 else {}
    curves = stage0.get("token_curves", {}) if stage0 else {}
    ocv = curves.get("opencode_decision2", {})
    vxv = curves.get("vertex_3_8_flash", {})
    macros += [
        "\\newcommand{\\PsixStageZeroKfRec}{" + _bool(g0.get("keyframe_recommended")) + "}",
        "\\newcommand{\\PsixStageZeroKfAcc}{" + _pct(g0.get("keyframe_triage_accuracy")) + "}",
        "\\newcommand{\\PsixStageZeroKfTokens}{" + _num(g0.get("keyframe_mean_input_tokens"), 0) + "}",
        "\\newcommand{\\PsixStageZeroVideoSlope}{" + _num(ocv.get("tokens_per_sec"), 0) + "}",
        "\\newcommand{\\PsixStageZeroVideoIntercept}{" + _num(ocv.get("intercept"), 0) + "}",
        "\\newcommand{\\PsixStageZeroVertexSlope}{" + _num(vxv.get("tokens_per_sec"), 0) + "}",
        "\\newcommand{\\PsixStageZeroNoiseTau}{" + _num(g0.get("suggested_noise_threshold"), 4) + "}",
        "\\newcommand{\\PsixStageZeroConfTau}{" + _num(g0.get("suggested_confidential_threshold"), 4) + "}",
        "\\newcommand{\\PsixStageZeroCost}{" + _num((stage0.get("api_usage") or {}).get("estimated_cost_usd"), 4) + "}",
    ]

    # M0
    rb = (m0.get("robust_bisect") or {}).get("summary", {}) if m0 else {}
    macros += [
        "\\newcommand{\\PsixMZeroPassed}{" + _bool((m0.get("assertions") or {}).get("all_passed")) + "}",
        "\\newcommand{\\PsixMZeroDagFixtures}{" + _int(((m0.get("propositions") or {}).get("prop4") or {}).get("n_fixtures")) + "}",
        "\\newcommand{\\PsixMZeroSingleErr}{" + _num((rb.get("single_votes1") or {}).get("mean_abs_error"), 3) + "}",
        "\\newcommand{\\PsixMZeroVotesErr}{" + _num((rb.get("votes3") or {}).get("mean_abs_error"), 3) + "}",
        "\\newcommand{\\PsixMZeroSymErr}{" + _num((rb.get("votes3_symmetric") or {}).get("mean_abs_error"), 3) + "}",
    ]

    # M1
    cal1 = m1.get("calibration", {}) if m1 else {}
    macros += [
        "\\newcommand{\\PsixMTauNoise}{" + _num(cal1.get("tau_noise"), 4) + "}",
        "\\newcommand{\\PsixMTauConf}{" + _num(cal1.get("tau_confidential"), 4) + "}",
    ]
    m1_rows: List[str] = []
    labels1 = {
        "append_only": "Append-Only Visual Memory",
        "uniform_every5": "Uniform Every-5",
        "ocr_text_sleep": "OCR + Text Sleep Memory",
        "proposed_sleep_memory": "Proposed Multimodal Sleep Memory",
    }
    for cond, label in labels1.items():
        c = m1c.get(cond, {})
        m1_rows.append(
            f"{label} & {_int(c.get('hits'))}/{_int(c.get('n'))} & {_pct(c.get('accuracy'))} {_ci_pct(c.get('accuracy_ci95'))} "
            f"& {_num(c.get('mean_context_frames'), 1)} & {_int(c.get('total_confidential_frames_sent'))} "
            f"& {_int(c.get('input_tokens'))} \\\\"
        )
        tag = {"append_only": "Append", "uniform_every5": "Uniform", "ocr_text_sleep": "OCR", "proposed_sleep_memory": "Proposed"}[cond]
        macros += [
            f"\\newcommand{{\\PsixMOne{tag}Hits}}{{{_int(c.get('hits'))}/{_int(c.get('n'))}}}",
            f"\\newcommand{{\\PsixMOne{tag}Acc}}{{{_pct(c.get('accuracy'))}}}",
            f"\\newcommand{{\\PsixMOne{tag}AccCI}}{{{_ci_pct(c.get('accuracy_ci95'))}}}",
            f"\\newcommand{{\\PsixMOne{tag}ConfSent}}{{{_int(c.get('total_confidential_frames_sent'))}}}",
            f"\\newcommand{{\\PsixMOne{tag}Tokens}}{{{_int(c.get('input_tokens'))}}}",
            f"\\newcommand{{\\PsixMOne{tag}Frames}}{{{_num(c.get('mean_context_frames'), 1)}}}",
        ]
    macros.append("\\newcommand{\\PsixMOneRows}{" + "\n".join(m1_rows) + "}")

    # M2
    ed = m2.get("event_detection", {}) if m2 else {}
    thr2 = ed.get("thresholds", {})
    macros += [
        "\\newcommand{\\PsixMTwoTauVideo}{" + _num(thr2.get("tau_video"), 4) + "}",
        "\\newcommand{\\PsixMTwoTauKF}{" + _num(thr2.get("tau_keyframe"), 4) + "}",
        "\\newcommand{\\PsixMTwoVideoDetRecall}{" + _pct((ed.get("video_direct_decision2") or {}).get("recall")) + "}",
        "\\newcommand{\\PsixMTwoVideoDetPrecision}{" + _pct((ed.get("video_direct_decision2") or {}).get("precision")) + "}",
        "\\newcommand{\\PsixMTwoVideoDetFOne}{" + _pct((ed.get("video_direct_decision2") or {}).get("f1")) + "}",
        "\\newcommand{\\PsixMTwoKfDetRecall}{" + _pct((ed.get("proposed_keyframe_triage") or {}).get("recall")) + "}",
        "\\newcommand{\\PsixMTwoKfDetPrecision}{" + _pct((ed.get("proposed_keyframe_triage") or {}).get("precision")) + "}",
        "\\newcommand{\\PsixMTwoKfDetFOne}{" + _pct((ed.get("proposed_keyframe_triage") or {}).get("f1")) + "}",
        "\\newcommand{\\PsixMTwoKfEventRecall}{" + _pct(ed.get("proposed_event_keyframe_recall")) + "}",
    ]
    m2_rows: List[str] = []
    labels2 = {
        "video_direct": "Video Direct (3.8-flash)",
        "uniform_frames": "Uniform Frames (5 imgs)",
        "proposed_keyframe_triage": "Proposed Keyframe + Decision2 Triage",
    }
    tags2 = {"video_direct": "Video", "uniform_frames": "Uniform", "proposed_keyframe_triage": "Proposed"}
    for cond, label in labels2.items():
        c = m2c.get(cond, {})
        m2_rows.append(
            f"{label} & {_int(c.get('hits'))}/{_int(c.get('n'))} & {_pct(c.get('accuracy'))} {_ci_pct(c.get('accuracy_ci95'))} "
            f"& {_int(c.get('arm_input_tokens'))} & \\${_num(c.get('arm_list_cost_usd'), 4)} & {_num(c.get('mean_latency_ms'), 1)} \\\\"
        )
        tag = tags2[cond]
        macros += [
            f"\\newcommand{{\\PsixMTwo{tag}Hits}}{{{_int(c.get('hits'))}/{_int(c.get('n'))}}}",
            f"\\newcommand{{\\PsixMTwo{tag}Acc}}{{{_pct(c.get('accuracy'))}}}",
            f"\\newcommand{{\\PsixMTwo{tag}AccCI}}{{{_ci_pct(c.get('accuracy_ci95'))}}}",
            f"\\newcommand{{\\PsixMTwo{tag}Tokens}}{{{_int(c.get('arm_input_tokens'))}}}",
            f"\\newcommand{{\\PsixMTwo{tag}Cost}}{{{_num(c.get('arm_list_cost_usd'), 4)}}}",
        ]
    macros.append("\\newcommand{\\PsixMTwoRows}{" + "\n".join(m2_rows) + "}")

    # M3
    m3_rows: List[str] = []
    labels3 = {
        "single_votes1": "Single (reprobe=1)",
        "votes3": "3-vote median (reprobe=3)",
        "votes3_symmetric": "3-vote + symmetric confirm",
    }
    tags3 = {"single_votes1": "Single", "votes3": "Votes", "votes3_symmetric": "Sym"}
    for method, label in labels3.items():
        s = m3m.get(method, {})
        m3_rows.append(
            f"{label} & {_num(s.get('mean_abs_error'), 3)} & {_int(s.get('median_abs_error'))} "
            f"& {_pct(s.get('exact_rate'))} & {_pct(s.get('within_1_rate'))} & {_num(s.get('mean_api_calls'), 2)} \\\\"
        )
        tag = tags3[method]
        macros += [
            f"\\newcommand{{\\PsixMThree{tag}MeanErr}}{{{_num(s.get('mean_abs_error'), 3)}}}",
            f"\\newcommand{{\\PsixMThree{tag}Exact}}{{{_pct(s.get('exact_rate'))}}}",
            f"\\newcommand{{\\PsixMThree{tag}Calls}}{{{_num(s.get('mean_api_calls'), 2)}}}",
        ]
    macros.append("\\newcommand{\\PsixMThreeRows}{" + "\n".join(m3_rows) + "}")

    # M4
    dag4 = m4.get("dag_purge", {}) if m4 else {}
    b1 = m4.get("boundary1_tiny_ui", {}) if m4 else {}
    b2 = m4.get("boundary2_edge_pii_toast", {}) if m4 else {}
    b3 = m4.get("boundary3_high_frequency_switch", {}) if m4 else {}
    macros += [
        "\\newcommand{\\PsixMFourDagComplete}{" + _int(dag4.get("complete_success_hits")) + "}",
        "\\newcommand{\\PsixMFourDagNaive}{" + _int(dag4.get("naive_shallow_success_hits")) + "}",
        "\\newcommand{\\PsixMFourDagFixtures}{" + _int(dag4.get("n_fixtures")) + "}",
        "\\newcommand{\\PsixMFourDagAllZero}{" + _bool(dag4.get("all_remaining_zero")) + "}",
        "\\newcommand{\\PsixMFourBOneAcc}{" + _pct(b1.get("accuracy")) + "}",
        "\\newcommand{\\PsixMFourBOneRecall}{" + _pct(b1.get("recall")) + "}",
        "\\newcommand{\\PsixMFourBOneFailed}{" + _bool(b1.get("boundary_failed")) + "}",
        "\\newcommand{\\PsixMFourBTwoRecall}{" + _pct(b2.get("recall")) + "}",
        "\\newcommand{\\PsixMFourBTwoRecallCI}{" + _ci_pct(b2.get("recall_ci95")) + "}",
        "\\newcommand{\\PsixMFourBTwoPrecision}{" + _pct(b2.get("precision")) + "}",
        "\\newcommand{\\PsixMFourBTwoFailed}{" + _bool(b2.get("boundary_failed")) + "}",
        "\\newcommand{\\PsixMFourBThreeMetaAcc}{" + _pct(b3.get("metadata_latest_accuracy")) + "}",
        "\\newcommand{\\PsixMFourBThreeVisualAcc}{" + _pct(b3.get("visual_latest_accuracy")) + "}",
        "\\newcommand{\\PsixMFourBThreeVisualCalls}{" + _num(b3.get("visual_mean_api_calls"), 2) + "}",
        "\\newcommand{\\PsixMFourBThreeStale}{" + _pct(b3.get("visual_stale_contamination_rate")) + "}",
        "\\newcommand{\\PsixMFourBThreeFailed}{" + _bool(b3.get("boundary_failed")) + "}",
    ]
    lat_rows: List[str] = []
    for layer, s in ((lat.get("summary") or {}).items() if lat else []):
        lat_rows.append(
            f"{_latex_escape(layer)} & {_num(s.get('mean_ms'), 1)} & {_num(s.get('median_ms'), 1)} "
            f"& {_num(s.get('p95_ms'), 1)} & {_num(s.get('iqr_ms'), 1)} \\\\"
        )
    macros.append("\\newcommand{\\PsixLatencyRows}{" + "\n".join(lat_rows) + "}")

    # Stats / confirmatory
    c1 = det.get("C1", {})
    c2 = det.get("C2", {})
    c3 = det.get("C3", {})
    c4 = det.get("C4", {})
    macros += [
        "\\newcommand{\\PsixCOneVerdict}{" + verdict("C1_supported") + "}",
        "\\newcommand{\\PsixCTwoVerdict}{" + verdict("C2_supported") + "}",
        "\\newcommand{\\PsixCThreeVerdict}{" + verdict("C3_supported") + "}",
        "\\newcommand{\\PsixCFourVerdict}{" + verdict("C4_supported") + "}",
        "\\newcommand{\\PsixCOneHits}{" + f"{_int(c1.get('a_hits'))}/{_int(c1.get('n'))} vs {_int(c1.get('b_hits'))}/{_int(c1.get('n'))}" + "}",
        "\\newcommand{\\PsixCTwoHits}{" + f"{_int(c2.get('a_hits'))}/{_int(c2.get('n'))} vs {_int(c2.get('b_hits'))}/{_int(c2.get('n'))}" + "}",
        "\\newcommand{\\PsixCThreeErr}{" + f"{_num(c3.get('a_mean_abs_error'), 3)} vs {_num(c3.get('b_mean_abs_error'), 3)}" + "}",
        "\\newcommand{\\PsixCFourHits}{" + f"{_int(c4.get('a_hits'))}/{_int(c4.get('n'))} vs {_int(c4.get('b_hits'))}/{_int(c4.get('n'))}" + "}",
        "\\newcommand{\\PsixCOneRawP}{" + _pval(holm.get("C1", {}).get("raw_p")) + "}",
        "\\newcommand{\\PsixCOneHolm}{" + _pval(holm.get("C1", {}).get("holm_adjusted_p")) + "}",
        "\\newcommand{\\PsixCTwoRawP}{" + _pval(holm.get("C2", {}).get("raw_p")) + "}",
        "\\newcommand{\\PsixCTwoHolm}{" + _pval(holm.get("C2", {}).get("holm_adjusted_p")) + "}",
        "\\newcommand{\\PsixCThreeRawP}{" + _pval(holm.get("C3", {}).get("raw_p")) + "}",
        "\\newcommand{\\PsixCThreeHolm}{" + _pval(holm.get("C3", {}).get("holm_adjusted_p")) + "}",
        "\\newcommand{\\PsixCFourRawP}{" + _pval(holm.get("C4", {}).get("raw_p")) + "}",
        "\\newcommand{\\PsixCFourHolm}{" + _pval(holm.get("C4", {}).get("holm_adjusted_p")) + "}",
        "\\newcommand{\\PsixCTwoNonInferiority}{" + _bool(det.get("C2_noninferiority_gate")) + "}",
        "\\newcommand{\\PsixCTwoDiffCI}{" + str((det.get("C2_newcombe_diff_ci") or {}).get("ci95", ["n/a", "n/a"])) + "}",
        "\\newcommand{\\PsixCTwoCostP}{" + _pval((det.get("C2_cost_wilcoxon") or {}).get("p_value")) + "}",
        "\\newcommand{\\PsixCTwoCostMean}{" + f"{_num((det.get('C2_cost_wilcoxon') or {}).get('a_mean'), 1)} vs {_num((det.get('C2_cost_wilcoxon') or {}).get('b_mean'), 1)}" + "}",
    ]
    holm_order = ["C1", "C2", "C3", "C4"]
    holm_rows = []
    for key in holm_order:
        row = holm.get(key, {})
        holm_rows.append(
            f"{key} & ${_pval(row.get('raw_p'))}$ & ${_pval(row.get('holm_adjusted_p'))}$ "
            f"& {'yes' if float(row.get('holm_adjusted_p', 1.0)) < 0.05 else 'no'} \\\\"
        )
    macros.append("\\newcommand{\\PsixHolmRows}{" + "\n".join(holm_rows) + "}")

    OUT.write_text("\n".join(macros) + "\n", encoding="utf-8")
    print(f"wrote {OUT}")


if __name__ == "__main__":
    main()
