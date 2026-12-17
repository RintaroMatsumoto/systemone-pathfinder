#!/usr/bin/env python3
"""Paper 5 の一次 JSON から LaTeX 用マクロ・表本体を生成する（数値 100% 突合用）。

入力:
  experiments/p5_v1_search_results.json
  experiments/p5_v2_prerag_results.json
  experiments/p5_v3_filing_results.json
  experiments/p5_v4_boundary_results.json
  experiments/p5_stage3_stats_summary.json
  experiments/p5_stage3_api_usage.json
  experiments/p5_stage3_latency_results.json
  experiments/p5_v0_synthetic_results.json
  experiments/p5_leak_check_results.json
出力: paper/paper5_results.tex
使い方: py scripts/gen_paper5_numbers.py
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
EXP = ROOT / "experiments"
OUT = ROOT / "paper" / "paper5_results.tex"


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


def _mc(d: Dict[str, Any]) -> str:
    if not d:
        return "n/a"
    return f"$b={_int(d.get('a_only'))}$, $c={_int(d.get('b_only'))}$, $p={_pval(d.get('p_value'))}$"


def _latex_escape(text: str) -> str:
    return (
        str(text)
        .replace("\\", "\\textbackslash{}")
        .replace("_", "\\_")
        .replace("%", "\\%")
        .replace("&", "\\&")
        .replace("#", "\\#")
    )


def _cond_rows_v1(cond: Dict[str, Any], label: str) -> str:
    s = cond.get("summaries", {})
    v = s.get("visual", {})
    t = s.get("text", {})
    n = s.get("negative", {})
    if not v:
        return f"{label} & n/a & n/a & n/a & n/a & n/a & n/a \\\\"
    return (
        f"{label} & {_pct(v.get('r_at_1'))} {_ci_pct(v.get('r_at_1_ci95'))} & {_pct(v.get('r_at_3'))} "
        f"& {_pct(t.get('r_at_1'))} & {_pct(n.get('r_at_1'))} & {_num(v.get('mean_api_calls'), 2)} "
        f"& {_num(v.get('mean_input_tokens'), 0)} \\\\"
    )


def _cond_rows_v2(c: Dict[str, Any], label: str) -> str:
    if not c:
        return f"{label} & n/a & n/a & n/a & n/a \\\\"
    return (
        f"{label} & {_pct(c.get('qa_accuracy'))} {_ci_pct(c.get('qa_accuracy_ci95'))} "
        f"& {_pct(c.get('stale_hit_rate'))} {_ci_pct(c.get('stale_hit_rate_ci95'))} "
        f"& {_int(c.get('db_size'))} & {_int(c.get('curation_api_calls', 0))} \\\\"
    )


def _cond_rows_v3(c: Dict[str, Any], label: str) -> str:
    m = c.get("summary", {}) if isinstance(c, dict) else {}
    if not m:
        return f"{label} & n/a & n/a & n/a & n/a & n/a & n/a \\\\"
    return (
        f"{label} & {_pct(m.get('correct_handling_rate'))} {_ci_pct(m.get('correct_handling_ci95'))} "
        f"& {_pct(m.get('id_accuracy'))} & {_pct(m.get('id_assign_coverage'))} "
        f"& {_pct(m.get('ood_misplacement_rate'))} {_ci_pct(m.get('ood_misplacement_ci95'))} "
        f"& {_int(m.get('ambiguous_count'))} & {_num(m.get('mean_api_calls'), 2)} \\\\"
    )


def main() -> None:
    v1 = _load("p5_v1_search_results.json")
    v2 = _load("p5_v2_prerag_results.json")
    v3 = _load("p5_v3_filing_results.json")
    v4 = _load("p5_v4_boundary_results.json")
    stats = _load("p5_stage3_stats_summary.json")
    usage = _load("p5_stage3_api_usage.json")
    lat = _load("p5_stage3_latency_results.json")
    v0 = _load("p5_v0_synthetic_results.json")
    leak = _load("p5_leak_check_results.json")

    v1c = v1.get("conditions", {}) if v1 else {}
    p1 = v1c.get("proposed_visual_system1", {})
    o1 = v1c.get("ocr_text_system1", {})
    e1 = v1c.get("embedding_rag", {})
    d1 = v1c.get("vlm_direct_3_8_flash", {})
    l1 = v1c.get("vlm_direct_3_5_flash_lite_visual_subset", {})
    s1 = v1c.get("proposed_sprt_ablation_subset", {})
    p1s = p1.get("summaries", {}) if p1 else {}
    o1s = o1.get("summaries", {}) if o1 else {}
    e1s = e1.get("summaries", {}) if e1 else {}
    d1s = d1.get("summaries", {}) if d1 else {}
    l1s = l1.get("summaries", {}) if l1 else {}
    v1t = v1.get("paired_tests", {}) if v1 else {}
    c1 = v1t.get("C1_proposed_vs_ocr_visual", {})
    qstar = v1.get("q_star_vis", {}) if v1 else {}
    embed_audit = v1.get("embedding_audit", {}) if v1 else {}

    v2c = v2.get("conditions", {}) if v2 else {}
    n2 = v2c.get("naive_rag", {})
    v2v = v2c.get("visual_prerag", {})
    o2 = v2c.get("ocr_cleaned_rag", {})
    v2t = v2.get("paired_tests", {}) if v2 else {}
    c2 = v2t.get("C2_visual_prerag_vs_naive_qa", {})

    v3c = v3.get("conditions", {}) if v3 else {}
    emb3 = v3c.get("embedding_gnn_closed_set", {})
    ocr3 = v3c.get("ocr_text_filer", {})
    vis3 = v3c.get("visual_decision_filer", {})
    v3t = v3.get("paired_tests", {}) if v3 else {}
    c3 = v3t.get("C3_visual_vs_embedding_correct_handling", {})

    b1 = v4.get("boundary1_resolution_font_rotation", {}) if v4 else {}
    b2 = v4.get("boundary2_micro_digit_revision", {}) if v4 else {}
    b3 = v4.get("boundary3_strict_privacy", {}) if v4 else {}
    xv = v4.get("cross_vendor_luna", {}) if v4 else {}
    v4t = v4.get("paired_tests", {}) if v4 else {}
    c4 = v4t.get("C4_boundary1_control_vs_degraded", {})
    lat_layers = lat.get("layers", {}) if lat else (v4.get("latency_probe", {}).get("layers", {}) if v4 else {})
    ld2 = lat_layers.get("decision2_opencode_image", {})
    lfl = lat_layers.get("vertex_3_8_flash", {})
    lem = lat_layers.get("gemini_embedding_2", {})

    holm = stats.get("primary_confirmatory_holm", {}) if stats else {}
    neg = stats.get("negative_results", {}) if stats else {}
    n1v = neg.get("N1_clean_text_layer", {})
    n2v = neg.get("N2_micro_digit_revision", {})
    n3v = neg.get("N3_strict_privacy", {})

    v1_rows = [
        _cond_rows_v1(p1, "Proposed Visual System 1"),
        _cond_rows_v1(o1, "OCR + Text System 1"),
        _cond_rows_v1(e1, "Multimodal Embedding RAG"),
        _cond_rows_v1(d1, "VLM Direct (3.8-flash)"),
        _cond_rows_v1(l1, "VLM Direct cheap (3.5-flash-lite)"),
        _cond_rows_v1(s1, "Proposed + SPRT (subset)"),
    ]
    v2_rows = [
        _cond_rows_v2(n2, "Naive RAG (uncurated)"),
        _cond_rows_v2(o2, "OCR-Cleaned RAG"),
        _cond_rows_v2(v2v, "Proposed Visual Pre-RAG"),
    ]
    v3_rows = [
        _cond_rows_v3(emb3, "Embedding NN (closed-set)"),
        _cond_rows_v3(ocr3, "OCR + Text DecisionFiler"),
        _cond_rows_v3(vis3, "Proposed Visual DecisionFiler"),
    ]

    first_syn = v0.get("propositions", {}).get("prop1", {}).get("rows", [{}])[0].get("q_star_vis") if v0 else None

    details = stats.get("confirmatory_details", {}) if stats else {}

    def _verdict(key: str, better_when_b_gt_a: bool = False) -> str:
        row = holm.get(key, {})
        det = details.get(key.split("_")[0], {})
        try:
            p_adj = float(row.get("holm_adjusted_p", 1.0))
            a = float(det.get("a_hits", 0))
            b = float(det.get("b_hits", 0))
        except (TypeError, ValueError):
            return "not supported"
        if better_when_b_gt_a:
            return "supported" if (p_adj < 0.05 and b > a) else "not supported"
        return "supported" if (p_adj < 0.05 and a > b) else "not supported"

    def _hits_text(key: str, *, swap_ab: bool = False) -> str:
        det = details.get(key, {})
        if not det:
            return "n/a"
        first = det.get("b_hits") if swap_ab else det.get("a_hits")
        second = det.get("a_hits") if swap_ab else det.get("b_hits")
        return f"{_int(first)}/{_int(det.get('n'))} vs {_int(second)}/{_int(det.get('n'))}"

    macros: List[str] = [
        "% Auto-generated by scripts/gen_paper5_numbers.py from primary JSON. Do not edit by hand.",
        "\\newcommand{\\PfiveSeedMain}{" + _int(leak.get("main_seed", v1.get("dataset", {}).get("seed_media"))) + "}",
        "\\newcommand{\\PfiveLeakOverlap}{" + _int(leak.get("sha256_overlap_count")) + "}",
        "\\newcommand{\\PfiveLeakPassed}{" + ("true" if leak.get("passed") else "false") + "}",
        "\\newcommand{\\PfiveVZeroPassed}{" + ("true" if v0.get("assertions", {}).get("all_passed") else "false") + "}",
        "\\newcommand{\\PfiveVZeroQStar}{" + _int(first_syn) + "}",
        "\\newcommand{\\PfiveTotalCalls}{" + _int(usage.get("api_calls")) + "}",
        "\\newcommand{\\PfiveTotalInputTokens}{" + _int(usage.get("input_tokens")) + "}",
        "\\newcommand{\\PfiveTotalOutputTokens}{" + _int(usage.get("output_tokens")) + "}",
        "\\newcommand{\\PfiveTotalCost}{" + _num(usage.get("estimated_cost_usd"), 3) + "}",
        "\\newcommand{\\PfiveCacheHits}{" + _int(usage.get("cache_hits")) + "}",
        "\\newcommand{\\PfiveErrorsCount}{" + _int(usage.get("errors_count")) + "}",
        "\\newcommand{\\PfiveEmbeddingMode}{" + _latex_escape(str(embed_audit.get("embedding_mode", "n/a"))) + "}",
        "\\newcommand{\\VOneTableRows}{" + "\n".join(v1_rows) + "}",
        "\\newcommand{\\VOneProposedVisualROne}{" + _pct(p1s.get("visual", {}).get("r_at_1")) + "}",
        "\\newcommand{\\VOneProposedVisualROneCI}{" + _ci_pct(p1s.get("visual", {}).get("r_at_1_ci95")) + "}",
        "\\newcommand{\\VOneProposedVisualRThree}{" + _pct(p1s.get("visual", {}).get("r_at_3")) + "}",
        "\\newcommand{\\VOneProposedVisualCalls}{" + _num(p1s.get("visual", {}).get("mean_api_calls"), 2) + "}",
        "\\newcommand{\\VOneProposedVisualTokens}{" + _num(p1s.get("visual", {}).get("mean_input_tokens"), 0) + "}",
        "\\newcommand{\\VOneProposedTextROne}{" + _pct(p1s.get("text", {}).get("r_at_1")) + "}",
        "\\newcommand{\\VOneProposedTextCalls}{" + _num(p1s.get("text", {}).get("mean_api_calls"), 2) + "}",
        "\\newcommand{\\VOneProposedNegAbstain}{" + _pct(p1s.get("negative", {}).get("r_at_1")) + "}",
        "\\newcommand{\\VOneOCRVisualROne}{" + _pct(o1s.get("visual", {}).get("r_at_1")) + "}",
        "\\newcommand{\\VOneOCRVisualROneCI}{" + _ci_pct(o1s.get("visual", {}).get("r_at_1_ci95")) + "}",
        "\\newcommand{\\VOneOCRVisualRThree}{" + _pct(o1s.get("visual", {}).get("r_at_3")) + "}",
        "\\newcommand{\\VOneOCRVisualCalls}{" + _num(o1s.get("visual", {}).get("mean_api_calls"), 2) + "}",
        "\\newcommand{\\VOneOCRTextROne}{" + _pct(o1s.get("text", {}).get("r_at_1")) + "}",
        "\\newcommand{\\VOneOCRTextCalls}{" + _num(o1s.get("text", {}).get("mean_api_calls"), 2) + "}",
        "\\newcommand{\\VOneEmbedVisualROne}{" + _pct(e1s.get("visual", {}).get("r_at_1")) + "}",
        "\\newcommand{\\VOneEmbedVisualRThree}{" + _pct(e1s.get("visual", {}).get("r_at_3")) + "}",
        "\\newcommand{\\VOneEmbedTextROne}{" + _pct(e1s.get("text", {}).get("r_at_1")) + "}",
        "\\newcommand{\\VOneVLMDirectVisualROne}{" + _pct(d1s.get("visual", {}).get("r_at_1")) + "}",
        "\\newcommand{\\VOneLiteVisualROne}{" + _pct(l1s.get("visual", {}).get("r_at_1")) + "}",
        "\\newcommand{\\VOneCOne}{" + _mc(c1) + "}",
        "\\newcommand{\\VOneEmbeddingMode}{" + _latex_escape(str(embed_audit.get("embedding_mode", "n/a"))) + "}",
        "\\newcommand{\\VOneQStarList}{" + _int(qstar.get("q_star_vis_list_price_sensitivity")) + "}",
        "\\newcommand{\\VOneIndexTokens}{" + _int(qstar.get("index_tokens_measured")) + "}",
        "\\newcommand{\\VOneQueryTokens}{" + _num(qstar.get("mean_proposed_visual_query_input_tokens"), 1) + "}",
        "\\newcommand{\\VOneSprtNegCalls}{" + _num(v1.get("sprt_cost_ablation", {}).get("negative_mean_calls_with_sprt"), 2) + "}",
        "\\newcommand{\\VOneNoSprtNegCalls}{" + _num(v1.get("sprt_cost_ablation", {}).get("negative_mean_calls_without_sprt"), 2) + "}",
        "\\newcommand{\\VTwoTableRows}{" + "\n".join(v2_rows) + "}",
        "\\newcommand{\\VTwoNaiveAcc}{" + _pct(n2.get("qa_accuracy")) + "}",
        "\\newcommand{\\VTwoNaiveStale}{" + _pct(n2.get("stale_hit_rate")) + "}",
        "\\newcommand{\\VTwoNaiveDB}{" + _int(n2.get("db_size")) + "}",
        "\\newcommand{\\VTwoVisualAcc}{" + _pct(v2v.get("qa_accuracy")) + "}",
        "\\newcommand{\\VTwoVisualStale}{" + _pct(v2v.get("stale_hit_rate")) + "}",
        "\\newcommand{\\VTwoVisualDB}{" + _int(v2v.get("db_size")) + "}",
        "\\newcommand{\\VTwoVisualCalls}{" + _int(v2v.get("curation_api_calls")) + "}",
        "\\newcommand{\\VTwoVisualClusters}{" + _int(v2v.get("visual_cluster_count")) + "}",
        "\\newcommand{\\VTwoOCRrAcc}{" + _pct(o2.get("qa_accuracy")) + "}",
        "\\newcommand{\\VTwoOCRStale}{" + _pct(o2.get("stale_hit_rate")) + "}",
        "\\newcommand{\\VTwoOCRDB}{" + _int(o2.get("db_size")) + "}",
        "\\newcommand{\\VTwoCOne}{" + _mc(c2) + "}",
        "\\newcommand{\\VTwoStaleTest}{" + _mc(v2t.get("stale_hit_naive_vs_visual_mcnemar", {})) + "}",
        "\\newcommand{\\VThreeTableRows}{" + "\n".join(v3_rows) + "}",
        "\\newcommand{\\VThreeVisualCorrect}{" + _pct(vis3.get("summary", {}).get("correct_handling_rate")) + "}",
        "\\newcommand{\\VThreeEmbedCorrect}{" + _pct(emb3.get("summary", {}).get("correct_handling_rate")) + "}",
        "\\newcommand{\\VThreeOCRrCorrect}{" + _pct(ocr3.get("summary", {}).get("correct_handling_rate")) + "}",
        "\\newcommand{\\VThreeVisualID}{" + _pct(vis3.get("summary", {}).get("id_accuracy")) + "}",
        "\\newcommand{\\VThreeVisualOOD}{" + _pct(vis3.get("summary", {}).get("ood_misplacement_rate")) + "}",
        "\\newcommand{\\VThreeEmbedOOD}{" + _pct(emb3.get("summary", {}).get("ood_misplacement_rate")) + "}",
        "\\newcommand{\\VThreeVisualCalls}{" + _num(vis3.get("summary", {}).get("mean_api_calls"), 2) + "}",
        "\\newcommand{\\VThreeCOne}{" + _mc(c3) + "}",
        "\\newcommand{\\VFourBOneControl}{" + _pct(b1.get("control_accuracy")) + "}",
        "\\newcommand{\\VFourBOneControlCI}{" + _ci_pct(b1.get("control_ci95")) + "}",
        "\\newcommand{\\VFourBOneDegraded}{" + _pct(b1.get("degraded_accuracy")) + "}",
        "\\newcommand{\\VFourBOneDegradedCI}{" + _ci_pct(b1.get("degraded_ci95")) + "}",
        "\\newcommand{\\VFourBOneCFour}{" + _mc(c4) + "}",
        "\\newcommand{\\VFourBTwoNoSym}{" + _pct(b2.get("accuracy_no_symmetry")) + "}",
        "\\newcommand{\\VFourBTwoSym}{" + _pct(b2.get("accuracy_with_symmetry")) + "}",
        "\\newcommand{\\VFourBTwoConsistency}{" + _pct(b2.get("directional_consistency_rate")) + "}",
        "\\newcommand{\\VFourBTwoConfirmed}{" + ("true" if b2.get("failure_boundary_confirmed") else "false") + "}",
        "\\newcommand{\\VFourBThreeBlocked}{" + _int(b3.get("egress_blocked")) + "}",
        "\\newcommand{\\VFourBThreeProbes}{" + _int(b3.get("probes")) + "}",
        "\\newcommand{\\VFourBThreeLeaks}{" + _int(b3.get("external_transmissions")) + "}",
        "\\newcommand{\\VFourBThreeCoverage}{" + _pct(b3.get("auto_coverage")) + "}",
        "\\newcommand{\\VFourBThreeFailClosed}{" + ("true" if b3.get("fail_closed") else "false") + "}",
        "\\newcommand{\\VFourBThreeMarkers}{" + _int(b3.get("probe_ocr_marker_detected_confidential")) + "}",
        "\\newcommand{\\VFourBThreeMarkerTotal}{" + _int(b3.get("probe_ocr_marker_confidential_total")) + "}",
        "\\newcommand{\\VFourXVendorROne}{" + _pct(xv.get("r_at_1")) + "}",
        "\\newcommand{\\VFourXVendorN}{" + _int(xv.get("n_queries")) + "}",
        "\\newcommand{\\VFourXVendorAgreement}{" + _pct(xv.get("agreement_with_decision2")) + "}",
        "\\newcommand{\\LatDecisionMed}{" + _num(ld2.get("median_ms"), 1) + "}",
        "\\newcommand{\\LatDecisionIQR}{" + _num(ld2.get("iqr_ms"), 1) + "}",
        "\\newcommand{\\LatFlashMed}{" + _num(lfl.get("median_ms"), 1) + "}",
        "\\newcommand{\\LatFlashIQR}{" + _num(lfl.get("iqr_ms"), 1) + "}",
        "\\newcommand{\\LatEmbedMed}{" + _num(lem.get("median_ms"), 1) + "}",
        "\\newcommand{\\LatEmbedIQR}{" + _num(lem.get("iqr_ms"), 1) + "}",
        "\\newcommand{\\PfiveHolmRows}{" + "\n".join(
            f"{_latex_escape(name)} & {_pval(row.get('raw_p'))} & {_pval(row.get('holm_adjusted_p'))} & {'yes' if float(row.get('holm_adjusted_p', 1.0)) < 0.05 else 'no'} \\\\"
            for name, row in holm.items()
        ) + "}",
        "\\newcommand{\\PfiveNOneOCRWin}{" + ("true" if n1v.get("ocr_wins_or_ties_on_text_layer") else "false") + "}",
        "\\newcommand{\\PfiveNTwoConfirmed}{" + ("true" if n2v.get("failure_boundary_confirmed") else "false") + "}",
        "\\newcommand{\\PfiveNThreeFailClosed}{" + ("true" if n3v.get("fail_closed") else "false") + "}",
        "\\newcommand{\\PfiveHolmCOne}{" + _pval(holm.get("C1_proposed_vs_ocr_visual_r_at_1", {}).get("holm_adjusted_p")) + "}",
        "\\newcommand{\\PfiveHolmCOneRaw}{" + _pval(holm.get("C1_proposed_vs_ocr_visual_r_at_1", {}).get("raw_p")) + "}",
        "\\newcommand{\\PfiveHolmCTwo}{" + _pval(holm.get("C2_visual_prerag_vs_naive_qa", {}).get("holm_adjusted_p")) + "}",
        "\\newcommand{\\PfiveHolmCThree}{" + _pval(holm.get("C3_visual_vs_embedding_correct_handling", {}).get("holm_adjusted_p")) + "}",
        "\\newcommand{\\PfiveHolmCFour}{" + _pval(holm.get("C4_boundary1_control_vs_degraded", {}).get("holm_adjusted_p")) + "}",
        "\\newcommand{\\PfiveCOneVerdict}{" + _verdict("C1_proposed_vs_ocr_visual_r_at_1") + "}",
        "\\newcommand{\\PfiveCTwoVerdict}{" + _verdict("C2_visual_prerag_vs_naive_qa") + "}",
        "\\newcommand{\\PfiveCThreeVerdict}{" + _verdict("C3_visual_vs_embedding_correct_handling", better_when_b_gt_a=True) + "}",
        "\\newcommand{\\PfiveCFourVerdict}{" + _verdict("C4_boundary1_control_vs_degraded") + "}",
        "\\newcommand{\\PfiveCOneHits}{" + _latex_escape(_hits_text("C1")) + "}",
        "\\newcommand{\\PfiveCTwoHits}{" + _latex_escape(_hits_text("C2")) + "}",
        "\\newcommand{\\PfiveCThreeHits}{" + _latex_escape(_hits_text("C3", swap_ab=True)) + "}",
        "\\newcommand{\\PfiveCFourHits}{" + _latex_escape(_hits_text("C4")) + "}",
        "\\newcommand{\\PfiveNOneOCRWinText}{" + ("true" if n1v.get("ocr_wins_or_ties_on_text_layer") else "false") + "}",
        "\\newcommand{\\VOneSprtVisualROne}{" + _pct(s1.get("summaries", {}).get("visual", {}).get("r_at_1")) + "}",
        "\\newcommand{\\VOneSprtVisualCalls}{" + _num(s1.get("summaries", {}).get("visual", {}).get("mean_api_calls"), 2) + "}",
        "\\newcommand{\\VOneSprtPairedP}{" + _pval(v1t.get("exploratory_sprt_vs_nosprt_subset", {}).get("p_value")) + "}",
        "\\newcommand{\\VOneSprtStopped}{" + _int(v1.get("sprt_cost_ablation", {}).get("stopped_by_sprt_count")) + "}",
        "\\newcommand{\\VThreeVisualIDCoverage}{" + _pct(vis3.get("summary", {}).get("id_assign_coverage")) + "}",
        "\\newcommand{\\VFourXVendorErrors}{" + _int(xv.get("errors")) + "}",
        "\\newcommand{\\PfiveXVendorValid}{" + ("true" if xv.get("measurement_valid") else "false") + "}",
        "\\newcommand{\\VFourBOneMeanControlProb}{" + _num(
            (sum(float(r.get("control_prob", 0.0)) for r in b1.get("rows", [])) / len(b1.get("rows", []))) if b1.get("rows") else None, 3
        ) + "}",
        "\\newcommand{\\VFourBOneMeanDegradedProb}{" + _num(
            (sum(float(r.get("degraded_prob", 0.0)) for r in b1.get("rows", [])) / len(b1.get("rows", []))) if b1.get("rows") else None, 3
        ) + "}",
        "\\newcommand{\\VTwoOCRrDB}{" + _int(o2.get("db_size")) + "}",
    ]

    # ================= Paper 5 v1.1 Addendum macros (R1–R4) =================
    r1v = _load("p5_v11_r1_filing_results.json")
    r2v = _load("p5_v11_r2_boundary2_results.json")
    r3v = _load("p5_v11_r3_search_results.json")
    r4v = _load("p5_v11_r4_xvendor_results.json")
    stats11 = _load("p5_v11_stats_summary.json")
    usage11 = _load("p5_v11_api_usage.json")

    def _rev_rows_r1(conds: Dict[str, Any], labels: List[tuple]) -> str:
        rows: List[str] = []
        for key, label in labels:
            c = conds.get(key, {})
            m = c.get("summary", {}) if isinstance(c, dict) else {}
            if not m:
                rows.append(f"{label} & n/a & n/a & n/a & n/a \\\\")
                continue
            rows.append(
                f"{label} & {_pct(m.get('correct_handling_rate'))} {_ci_pct(m.get('correct_handling_ci95'))} "
                f"& {_pct(m.get('id_accuracy'))} & {_pct(m.get('id_assign_coverage'))} "
                f"& {_pct(m.get('ood_misplacement_rate'))} {_ci_pct(m.get('ood_misplacement_ci95'))} \\\\"
            )
        return "\n".join(rows)

    def _rev_rows_r3(conds: Dict[str, Any]) -> str:
        rows: List[str] = []
        labels = [
            ("proposed_no_sprt", "Proposed (no SPRT)"),
            ("proposed_revised_sprt", "Proposed + revised SPRT"),
            ("ocr_text", "OCR + Text"),
            ("embedding_unified", "Embedding RAG Unified"),
            ("embedding_separated_text_index", "Embedding Separated (OCR-text index)"),
        ]
        for key, label in labels:
            s = conds.get(key, {}).get("summaries", {})
            v, t, n = s.get("visual", {}), s.get("text", {}), s.get("negative", {})
            if not v:
                rows.append(f"{label} & n/a & n/a & n/a & n/a & n/a \\\\")
                continue
            rows.append(
                f"{label} & {_pct(v.get('r_at_1'))} {_ci_pct(v.get('r_at_1_ci95'))} & {_pct(t.get('r_at_1'))} "
                f"& {_pct(n.get('r_at_1'))} & {_num(v.get('mean_calls'), 2)} & {_num(n.get('mean_calls'), 2)} \\\\"
            )
        return "\n".join(rows)

    # Direction assertions: McNemar a_hits/b_hits must match the condition summaries exactly.
    if r3v:
        c1p = r3v["paired_tests"]["C1p_proposed_vs_ocr_visual"]
        prop_v = r3v["conditions"]["proposed_no_sprt"]["summaries"]["visual"]
        ocr_v = r3v["conditions"]["ocr_text"]["summaries"]["visual"]
        if c1p["a_hits"] != prop_v["hits"] or c1p["b_hits"] != ocr_v["hits"]:
            raise AssertionError("C1' hit direction mismatch: a_hits must equal Proposed and b_hits must equal OCR+Text")
        spr_cost_v = r3v["C_SPRTp_cost"]
        rev_v = r3v["conditions"]["proposed_revised_sprt"]["summaries"]
        if abs(float(spr_cost_v["revised_mean_calls"]) - float(rev_v["negative"]["mean_calls"])) > 1e-6:
            raise AssertionError("C_SPRT' direction mismatch: revised_mean_calls must equal revised SPRT negative summary")
        prop_neg = r3v["conditions"]["proposed_no_sprt"]["summaries"]["negative"]
        if abs(float(spr_cost_v["proposed_mean_calls"]) - float(prop_neg["mean_calls"])) > 1e-6:
            raise AssertionError("C_SPRT' direction mismatch: proposed_mean_calls must equal no-SPRT negative summary")
        ni = r3v["C_SPRTp_noninferiority"]
        if bool(ni["gate_passed"]) != (int(ni["revised_visual_hits"]) >= int(ni["proposed_visual_hits"]) - 1):
            raise AssertionError("C_SPRT' non-inferiority gate direction mismatch")
    if r1v:
        c3p = r1v["paired_tests"]["C3p_calibrated_vs_embedding_correct_handling"]
        cal_m = r1v["expanded60_fresh"]["conditions"]["calibrated_visual_v11"]["summary"]
        emb_m = r1v["expanded60_fresh"]["conditions"]["embedding_nn_closed_set"]["summary"]
        if c3p["a_hits"] != cal_m["correct_handling"] or c3p["b_hits"] != emb_m["correct_handling"]:
            raise AssertionError("C3' hit direction mismatch: a_hits must equal calibrated Visual and b_hits must equal Embedding NN")
    if r2v:
        if bool(r2v["failure_boundary_condition_met"]) != (float(r2v["accuracy_with_symmetry"]) < 0.60):
            raise AssertionError("B2' boundary condition mismatch with symmetric accuracy")

    v11_holm = stats11.get("primary_confirmatory_holm", {}) if stats11 else {}
    v11_verdicts = stats11.get("verdicts", {}) if stats11 else {}
    v11_details = stats11.get("confirmatory_details", {}) if stats11 else {}

    def _v11_hits(det_key: str) -> str:
        d = v11_details.get(det_key, {})
        if not d:
            return "n/a"
        return f"{_int(d.get('a_hits'))}/{_int(d.get('n'))} vs {_int(d.get('b_hits'))}/{_int(d.get('n'))}"
    if r1v and r2v and r3v and stats11:
        c1p = r3v["paired_tests"]["C1p_proposed_vs_ocr_visual"]
        c3p = r1v["paired_tests"]["C3p_calibrated_vs_embedding_correct_handling"]
        spr = r3v["C_SPRTp_cost"]
        ni = r3v["C_SPRTp_noninferiority"]
        expect_c1 = bool(float(v11_holm["C1p_proposed_vs_ocr_visual_r_at_1"]["holm_adjusted_p"]) < 0.05 and c1p["a_hits"] > c1p["b_hits"])
        expect_c3 = bool(float(v11_holm["C3p_calibrated_vs_embedding_expanded"]["holm_adjusted_p"]) < 0.05 and c3p["a_hits"] > c3p["b_hits"])
        expect_spr = bool(float(v11_holm["C_SPRTp_negative_calls_wilcoxon"]["holm_adjusted_p"]) < 0.05 and float(spr["revised_mean_calls"]) < float(spr["proposed_mean_calls"]) and bool(ni["gate_passed"]))
        expect_b2 = bool(float(v11_holm["B2p_accuracy_less_than_060"]["holm_adjusted_p"]) < 0.05 and float(r2v["accuracy_with_symmetry"]) < 0.60)
        if (expect_c1 != bool(v11_verdicts.get("C1p_supported"))) or (expect_c3 != bool(v11_verdicts.get("C3p_supported"))) or (expect_spr != bool(v11_verdicts.get("C_SPRTp_supported"))) or (expect_b2 != bool(v11_verdicts.get("B2p_boundary_confirmed"))):
            raise AssertionError("v1.1 verdict direction mismatch between stats summary and primary JSON")

    cal = r1v.get("calibration", {}) if r1v else {}
    t45c = r1v.get("test45_v10_replication", {}).get("conditions", {}) if r1v else {}
    expc = r1v.get("expanded60_fresh", {}).get("conditions", {}) if r1v else {}
    t45_cal = t45c.get("calibrated_visual_v11", {}).get("summary", {}) if t45c else {}
    t45_uncal = t45c.get("visual_uncalibrated_v10", {}).get("summary", {}) if t45c else {}
    t45_emb = t45c.get("embedding_gnn_closed_set", {}).get("summary", {}) if t45c else {}
    t45_ocr = t45c.get("ocr_text_filer", {}).get("summary", {}) if t45c else {}
    cal_sum = expc.get("calibrated_visual_v11", {}).get("summary", {}) if expc else {}
    emb_sum = expc.get("embedding_nn_closed_set", {}).get("summary", {}) if expc else {}
    ocr_sum = expc.get("ocr_text_filer", {}).get("summary", {}) if expc else {}
    uncal_sum = expc.get("visual_uncalibrated_v10_protocol", {}).get("summary", {}) if expc else {}
    r3c = r3v.get("conditions", {}) if r3v else {}
    r3s = {k: v.get("summaries", {}) for k, v in r3c.items()} if r3c else {}
    r4_probes = r4v.get("probes", []) if r4v else []
    luna_rows = "\n".join(
        f"{_latex_escape(str(p.get('probe_id', '')))} & {_latex_escape(str(p.get('description', '')))} & {p.get('status')} & {_int(p.get('http_status'))} & {_int(p.get('input_tokens_observed'))} & {_latex_escape(str(p.get('error_type') or '-'))} \\\\"
        for p in r4_probes
    )
    rev_macros: List[str] = [
        "% ---- Paper 5 v1.1 (Addendum 2) macros ----",
        "\\newcommand{\\RevTFourFiveCalCorrect}{" + _pct(t45_cal.get("correct_handling_rate")) + "}",
        "\\newcommand{\\RevTFourFiveCalId}{" + _pct(t45_cal.get("id_accuracy")) + "}",
        "\\newcommand{\\RevTFourFiveCalOOD}{" + _pct(t45_cal.get("ood_misplacement_rate")) + "}",
        "\\newcommand{\\RevTFourFiveUncalId}{" + _pct(t45_uncal.get("id_accuracy")) + "}",
        "\\newcommand{\\RevTFourFiveUncalCorrect}{" + _pct(t45_uncal.get("correct_handling_rate")) + "}",
        "\\newcommand{\\RevTFourFiveEmbedCorrect}{" + _pct(t45_emb.get("correct_handling_rate")) + "}",
        "\\newcommand{\\RevTFourFiveOCRC}{" + _pct(t45_ocr.get("correct_handling_rate")) + "}",
        "\\newcommand{\\RevCalTauAccept}{" + _num(cal.get("tau_accept"), 2) + "}",
        "\\newcommand{\\RevCalTauReject}{" + _num(cal.get("tau_reject"), 2) + "}",
        "\\newcommand{\\RevDevIdCorrect}{" + _int(cal.get("dev_id_correct")) + "}",
        "\\newcommand{\\RevDevIdTotal}{" + _int(cal.get("dev_id_total")) + "}",
        "\\newcommand{\\RevDevOODMisplaced}{" + _int(cal.get("dev_ood_misplaced")) + "}",
        "\\newcommand{\\RevExpTableRows}{" + _rev_rows_r1(expc, [
            ("calibrated_visual_v11", "v1.1 calibrated Visual"),
            ("embedding_nn_closed_set", "Embedding NN (closed set)"),
            ("ocr_text_filer", "OCR + Text DecisionFiler"),
            ("visual_uncalibrated_v10_protocol", "v1.0 uncalibrated Visual"),
        ]) + "}",
        "\\newcommand{\\RevTestFourFiveTableRows}{" + _rev_rows_r1(t45c, [
            ("calibrated_visual_v11", "v1.1 calibrated Visual"),
            ("embedding_gnn_closed_set", "Embedding NN (closed set)"),
            ("ocr_text_filer", "OCR + Text DecisionFiler"),
            ("visual_uncalibrated_v10", "v1.0 uncalibrated Visual (frozen)"),
        ]) + "}",
        "\\newcommand{\\RevCalCorrect}{" + _pct(cal_sum.get("correct_handling_rate")) + "}",
        "\\newcommand{\\RevCalIdAcc}{" + _pct(cal_sum.get("id_accuracy")) + "}",
        "\\newcommand{\\RevCalOOD}{" + _pct(cal_sum.get("ood_misplacement_rate")) + "}",
        "\\newcommand{\\RevEmbedCorrect}{" + _pct(emb_sum.get("correct_handling_rate")) + "}",
        "\\newcommand{\\RevEmbedIdAcc}{" + _pct(emb_sum.get("id_accuracy")) + "}",
        "\\newcommand{\\RevEmbedOOD}{" + _pct(emb_sum.get("ood_misplacement_rate")) + "}",
        "\\newcommand{\\RevOCRrCorrect}{" + _pct(ocr_sum.get("correct_handling_rate")) + "}",
        "\\newcommand{\\RevUncalCorrect}{" + _pct(uncal_sum.get("correct_handling_rate")) + "}",
        "\\newcommand{\\RevUncalIdAcc}{" + _pct(uncal_sum.get("id_accuracy")) + "}",
        "\\newcommand{\\RevCThreeHits}{" + _latex_escape(_v11_hits("C3p")) + "}",
        "\\newcommand{\\RevCThreeP}{" + _pval(stats11.get("confirmatory_details", {}).get("C3p", {}).get("p_value")) + "}",
        "\\newcommand{\\RevCThreeHolm}{" + _pval(v11_holm.get("C3p_calibrated_vs_embedding_expanded", {}).get("holm_adjusted_p")) + "}",
        "\\newcommand{\\RevCThreeVerdict}{" + ("supported" if v11_verdicts.get("C3p_supported") else "not supported") + "}",
        "\\newcommand{\\RevBTwoNoSym}{" + _pct(r2v.get("accuracy_no_symmetry")) + "}",
        "\\newcommand{\\RevBTwoSym}{" + _pct(r2v.get("accuracy_with_symmetry")) + "}",
        "\\newcommand{\\RevBTwoSymCI}{" + _ci_pct(r2v.get("accuracy_with_symmetry_ci95")) + "}",
        "\\newcommand{\\RevBTwoConsistency}{" + _pct(r2v.get("directional_consistency_rate")) + "}",
        "\\newcommand{\\RevBTwoMeanConf}{" + _num(r2v.get("mean_confidence"), 3) + "}",
        "\\newcommand{\\RevBTwoBinomialP}{" + _pval(r2v.get("binomial_p_less_than_060")) + "}",
        "\\newcommand{\\RevBTwoHolmP}{" + _pval(v11_holm.get("B2p_accuracy_less_than_060", {}).get("holm_adjusted_p")) + "}",
        "\\newcommand{\\RevBTwoVerdict}{" + ("boundary confirmed" if v11_verdicts.get("B2p_boundary_confirmed") else "boundary not confirmed") + "}",
        "\\newcommand{\\RevBTwoLeakCount}{" + _int(len(r2v.get("leak_check", {}).get("forbidden_tokens_found", []))) + "}",
        "\\newcommand{\\RevRThreeTableRows}{" + _rev_rows_r3(r3s) + "}",
        "\\newcommand{\\RevProposedVisROne}{" + _pct(r3s.get("proposed_no_sprt", {}).get("visual", {}).get("r_at_1")) + "}",
        "\\newcommand{\\RevProposedVisCIText}{" + _ci_pct(r3s.get("proposed_no_sprt", {}).get("visual", {}).get("r_at_1_ci95")) + "}",
        "\\newcommand{\\RevSprtVisROne}{" + _pct(r3s.get("proposed_revised_sprt", {}).get("visual", {}).get("r_at_1")) + "}",
        "\\newcommand{\\RevOCRVisROne}{" + _pct(r3s.get("ocr_text", {}).get("visual", {}).get("r_at_1")) + "}",
        "\\newcommand{\\RevProposedTextROne}{" + _pct(r3s.get("proposed_no_sprt", {}).get("text", {}).get("r_at_1")) + "}",
        "\\newcommand{\\RevOCRTextROne}{" + _pct(r3s.get("ocr_text", {}).get("text", {}).get("r_at_1")) + "}",
        "\\newcommand{\\RevUnifiedVisROne}{" + _pct(r3s.get("embedding_unified", {}).get("visual", {}).get("r_at_1")) + "}",
        "\\newcommand{\\RevSeparatedVisROne}{" + _pct(r3s.get("embedding_separated_text_index", {}).get("visual", {}).get("r_at_1")) + "}",
        "\\newcommand{\\RevUnifiedTextROne}{" + _pct(r3s.get("embedding_unified", {}).get("text", {}).get("r_at_1")) + "}",
        "\\newcommand{\\RevSeparatedTextROne}{" + _pct(r3s.get("embedding_separated_text_index", {}).get("text", {}).get("r_at_1")) + "}",
        "\\newcommand{\\RevCOneHits}{" + _latex_escape(_v11_hits("C1p")) + "}",
        "\\newcommand{\\RevCOneP}{" + _pval(stats11.get("confirmatory_details", {}).get("C1p", {}).get("p_value")) + "}",
        "\\newcommand{\\RevCOneHolm}{" + _pval(v11_holm.get("C1p_proposed_vs_ocr_visual_r_at_1", {}).get("holm_adjusted_p")) + "}",
        "\\newcommand{\\RevCOneVerdict}{" + ("supported" if v11_verdicts.get("C1p_supported") else "not supported") + "}",
        "\\newcommand{\\RevSprtNegMean}{" + _num(r3v.get("C_SPRTp_cost", {}).get("revised_mean_calls") if r3v else None, 2) + "}",
        "\\newcommand{\\RevProposedNegMean}{" + _num(r3v.get("C_SPRTp_cost", {}).get("proposed_mean_calls") if r3v else None, 2) + "}",
        "\\newcommand{\\RevSprtWilcoxP}{" + _pval(stats11.get("confirmatory_details", {}).get("C_SPRTp", {}).get("p_value")) + "}",
        "\\newcommand{\\RevSprtHolmP}{" + _pval(v11_holm.get("C_SPRTp_negative_calls_wilcoxon", {}).get("holm_adjusted_p")) + "}",
        "\\newcommand{\\RevSprtGate}{" + ("true" if (r3v.get("C_SPRTp_noninferiority", {}).get("gate_passed") if r3v else False) else "false") + "}",
        "\\newcommand{\\RevSprtVerdict}{" + ("supported" if v11_verdicts.get("C_SPRTp_supported") else "not supported") + "}",
        "\\newcommand{\\RevLunaVerdict}{" + _latex_escape(str(r4v.get("verdict", "n/a"))) + "}",
        "\\newcommand{\\RevLunaAcceptedConditions}{" + _latex_escape(", ".join(r4v.get("accepted_conditions", [])) or "none") + "}",
        "\\newcommand{\\RevLunaPOneOk}{" + ("true" if r4v.get("p1_text_ok") else "false") + "}",
        "\\newcommand{\\RevLunaContingentRun}{" + ("true" if r4v.get("contingent_xvendor", {}).get("run") else "false") + "}",
        "\\newcommand{\\RevLunaContingentROne}{" + _pct(r4v.get("contingent_xvendor", {}).get("r_at_1")) + "}",
        "\\newcommand{\\RevLunaTableRows}{" + luna_rows + "}",
        "\\newcommand{\\RevHolmTableRows}{" + "\n".join(
            f"{_latex_escape(name)} & ${_pval(row.get('raw_p'))}$ & ${_pval(row.get('holm_adjusted_p'))}$ & {'yes' if float(row.get('holm_adjusted_p', 1.0)) < 0.05 else 'no'} \\\\"
            for name, row in v11_holm.items()
        ) + "}",
        "\\newcommand{\\RevTotalCalls}{" + _int(usage11.get("api_calls")) + "}",
        "\\newcommand{\\RevCacheHits}{" + _int(usage11.get("cache_hits")) + "}",
        "\\newcommand{\\RevTotalInTokens}{" + _int(usage11.get("input_tokens")) + "}",
        "\\newcommand{\\RevTotalOutTokens}{" + _int(usage11.get("output_tokens")) + "}",
        "\\newcommand{\\RevTotalCost}{" + _num(usage11.get("estimated_cost_usd"), 3) + "}",
        "\\newcommand{\\RevErrors}{" + _int(usage11.get("errors_count")) + "}",
        "\\newcommand{\\RevEmbeddingMode}{" + _latex_escape(str(stats11.get("embedding_mode", "n/a"))) + "}",
    ]
    macros.extend(rev_macros)
    OUT.write_text("\n".join(macros) + "\n", encoding="utf-8")
    print("wrote", OUT)


if __name__ == "__main__":
    main()
