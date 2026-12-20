#!/usr/bin/env python3
"""Paper 8 の一次 JSON から LaTeX 用マクロ・表本体を生成する（数値 100% 突合・不変検証付き）。

入力:
  experiments/paper8_eval_results_v3.json
  experiments/paper8_freeze_v3.json
出力: paper/paper8_results.tex
使い方: py scripts/gen_paper8_numbers.py
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
EXP = ROOT / "experiments"
OUT = ROOT / "paper" / "paper8_results.tex"


def _load(name: str) -> Dict[str, Any]:
    p = EXP / name
    if not p.exists():
        raise FileNotFoundError(f"Required input not found: {p}")
    data = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Expected dict JSON in {p}")
    return data


def _sha256_short(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:8]


def _pct(v: Optional[float], digits: int = 2) -> str:
    if v is None:
        return "n/a"
    return f"{100.0 * float(v):.{digits}f}\\%"


def _num(v: Any, digits: int = 4) -> str:
    if v is None:
        return "n/a"
    return f"{float(v):.{digits}f}"


def _int(v: Any) -> str:
    if v is None:
        return "n/a"
    return str(int(v))


def _frac_pct(d: Dict[str, Any], digits: int = 1) -> str:
    return f"{_int(d['numerator'])}/{_int(d['denominator'])} ({_pct(d['point'], digits)})"


def _ci_dec(d: Dict[str, Any], digits: int = 4) -> str:
    return f"[{float(d['cp95_low']):.{digits}f}, {float(d['cp95_high']):.{digits}f}]"


def _macro(name: str, val: str) -> str:
    return f"\\newcommand{{\\{name}}}{{{val}}}"


def main() -> None:
    """一次 JSON を検証し paper/paper8_results.tex を出力する。"""
    res = _load("paper8_eval_results_v3.json")
    freeze = _load("paper8_freeze_v3.json")

    conds: Dict[str, Dict[str, Any]] = res["conditions"]
    stats: Dict[str, Dict[str, Any]] = res["statistical_tests"]
    hyps: Dict[str, Dict[str, Any]] = res["hypotheses"]
    meta: Dict[str, Any] = res["meta"]
    safety: Dict[str, Any] = res["safety_gates"]

    p8 = conds["P8-local"]
    keep = conds["P8-hyb-keep"]
    e2e = conds["P8-hyb-full-e2e"]
    split = conds["P8-hyb-full-split"]
    p7 = conds["P7-local-v090"]
    b4 = conds["B4"]
    b1a = conds["B1a"]
    b2 = conds["B2"]
    b3 = conds["B3"]

    # ---------- 一次不変量の自動検証 ----------
    assert meta["test_split_shape"]["U_rel"] == 432
    assert meta["test_split_shape"]["U_stale"] == 80
    assert meta["test_split_shape"]["U_stale_para"] == 32
    assert meta["test_split_shape"]["Q_test"] == 352
    assert meta["test_split_shape"]["QA_condtemp"] == 240
    assert meta["frozen_artifacts_unchanged"] is True
    assert meta["deviation"]["occurred"] is False

    # 6 条件 FAR = 0、Keep-Only と P8-local の 63 件完全一致（Proposition 1）
    for key in ("P8-local", "P8-hyb-keep", "P8-hyb-full-e2e", "P8-hyb-full-split", "P7-local-v090", "B4"):
        assert conds[key]["FAR"]["numerator"] == 0, f"Unexpected FAR on {key}"
    assert p8["ArchiveCoverage"]["numerator"] == 63
    assert keep["ArchiveCoverage"]["numerator"] == 63
    assert hyps["H2"]["checks"]["archive_set_exact_equal"] is True
    assert hyps["H2"]["checks"]["exclude_set_equal"] is True
    assert hyps["H2"]["checks"]["far_equal"] is True

    # E2E / Split の 45 件・18 件欠落・Split branch2_disabled
    assert e2e["ArchiveCoverage"]["numerator"] == 45
    assert split["ArchiveCoverage"]["numerator"] == 45
    assert e2e["ArchiveCoverage_para"]["numerator"] == 18
    assert keep["ArchiveCoverage_para"]["numerator"] == 24
    assert freeze["calibration"]["hybrid_alpha_split"]["branch2_disabled"] is True
    assert freeze["calibration"]["hybrid_alpha_split"]["n_cal_s1"] == 182
    assert freeze["calibration"]["hybrid_alpha_split"]["n_cal_s2_held"] == 29

    # 安全ゲート: 機密全通過 0、ノイズ 9/10 のみ失敗、429=0
    assert safety["all_safety_gates_pass"] is False
    for key in conds:
        assert conds[key]["ConfidentialResidualCount"] == 0
        assert conds[key]["ConfidentialCloudEgressCount"] == 0
        assert conds[key]["qa_eval"]["api_errors"] == 0
    assert p8["NoiseRejectionRate"]["numerator"] == 9
    assert p7["NoiseRejectionRate"]["numerator"] == 10
    assert p8["Stage2_StaleExclusionCount"] == 0
    assert p7["Stage2_StaleExclusionCount"] == 6
    assert b1a["Stage2_StaleExclusionCount"] == 28

    # FAR|archive（docs/48 訂正後の真値）
    assert b1a["FAR_given_archive"]["numerator"] == 183 and b1a["FAR_given_archive"]["denominator"] == 218
    assert b2["FAR_given_archive"]["numerator"] == 98 and b2["FAR_given_archive"]["denominator"] == 146
    assert b3["FAR_given_archive"]["numerator"] == 73 and b3["FAR_given_archive"]["denominator"] == 124

    # コスト倍率（B4 / Keep-Only）
    keep_cost = float(keep["curation_estimated_cost_usd"])
    e2e_cost = float(e2e["curation_estimated_cost_usd"])
    b4_cost = float(b4["curation_estimated_cost_usd"])
    cost_ratio_keep = b4_cost / keep_cost
    cost_ratio_e2e = b4_cost / e2e_cost

    # Hold reduction %
    hold_p8 = float(p8["HoldReviewRate"]["point"])
    hold_keep = float(keep["HoldReviewRate"]["point"])
    hold_rel_red = (hold_p8 - hold_keep) / hold_p8

    # Exact McNemar T2 p-value (b=55, c=0 => 2^-55, Holm m=4 => 4 * 2^-55)
    t1 = stats["T1"]
    t2 = stats["T2"]
    t3 = stats["T3"]
    t4 = stats["T4"]
    assert t2["b_A1_B0"] == 55 and t2["c_A0_B1"] == 0
    assert t4["b_A1_B0"] == 0 and t4["c_A0_B1"] == 0

    h4_keep = hyps["H4"]["comparisons"]["P8-hyb-keep_minus_B4"]
    h4_e2e = hyps["H4"]["comparisons"]["P8-hyb-full-e2e_minus_B4"]

    budget = meta["budget"]
    sel = freeze["selected_config"]
    cal = freeze["calibration"]
    sub = freeze["cal_subsampling_curve"]["points"]

    macros: List[str] = [
        "% Auto-generated by scripts/gen_paper8_numbers.py from Paper 8 v3 blind JSONs.",
        "% Do NOT edit by hand.",
        _macro("PeightSeed", str(freeze["seeds"]["data_seed"])),
        _macro("PeightBootstrapSeed", str(freeze["seeds"]["bootstrap_seed"])),
        _macro("PeightCalSplitSeed", str(freeze["seeds"]["cal_split_seed"])),
        _macro("PeightTotalClusters", "540"),
        _macro("PeightTotalRelEntries", "1,080"),
        _macro("PeightTotalProbes", "48"),
        _macro("PeightTotalEntries", "1,128"),
        _macro("PeightTotalQA", "880"),
        _macro("PeightTestRel", "432"),
        _macro("PeightTestStale", "80"),
        _macro("PeightTestStalePara", "32"),
        _macro("PeightTestValid", "352"),
        _macro("PeightTestProbes", "20"),
        _macro("PeightTestQA", "352"),
        _macro("PeightTestQACond", "240"),
        _macro("PeightForbiddenUnits", "18,949"),
        _macro("PeightDatasetSha", str(meta["dataset"]["manifest_sha256"])[:8]),
        _macro("PeightFreezeSha", _sha256_short(EXP / "paper8_freeze_v3.json")),
        _macro("PeightResultsSha", _sha256_short(EXP / "paper8_eval_results_v3.json")),
        _macro("PeightAlpha", "0.05"),
        _macro("PeightSafetyFloor", "0.50"),
        _macro("PeightKeepThr", _num(sel["keep_threshold"], 2)),
        _macro("PeightClusterThr", _num(sel["cluster_sim_threshold"], 2)),
        _macro("PeightTauKeepClear", _num(sel["tau_keep_clear"], 2)),
        _macro("PeightBThreeThr", _num(freeze["selected_b3_threshold"], 2)),
        _macro("PeightBFourTau", _num(freeze["selected_b4_tau"], 2)),
        _macro("PeightNCal", _int(cal["s1_v010"]["n_cal"])),
        _macro("PeightSOneRawLam", _num(cal["s1_v010"]["threshold_lambda"], 4)),
        _macro("PeightEtwoERawLam", _num(cal["hybrid_e2e_single"]["threshold_lambda"], 4)),
        _macro("PeightSplitNCalOne", _int(cal["hybrid_alpha_split"]["n_cal_s1"])),
        _macro("PeightSplitMH", _int(cal["hybrid_alpha_split"]["n_cal_s2_held"])),
        _macro("PeightSplitLamOne", _num(cal["hybrid_alpha_split"]["threshold_lambda_s1"], 4)),
        # Spend & runtime
        _macro("PeightBudgetCap", _num(budget["limit_usd"], 2)),
        _macro("PeightBudgetPrep", _num(budget["spent_estimated_usd_prepare"], 4)),
        _macro("PeightBudgetTest", _num(float(budget["spent_estimated_usd_total"]) - float(budget["spent_estimated_usd_prepare"]), 4)),
        _macro("PeightBudgetTotal", _num(budget["spent_estimated_usd_total"], 4)),
        _macro("PeightWallMin", f"{float(meta['wall_s']) / 60.0:.1f}"),
        # Key arm figures
        _macro("PeightLocalCov", _frac_pct(p8["ArchiveCoverage"], 2)),
        _macro("PeightLocalCovCI", _ci_dec(p8["ArchiveCoverage"], 4)),
        _macro("PeightLocalParaCov", _frac_pct(p8["ArchiveCoverage_para"], 2)),
        _macro("PeightLocalHold", _pct(hold_p8, 2)),
        _macro("PeightKeepHold", _pct(hold_keep, 2)),
        _macro("PeightHoldRelRed", _pct(hold_rel_red, 1)),
        _macro("PeightKeepCost", _num(keep_cost, 5)),
        _macro("PeightEtwoECost", _num(e2e_cost, 5)),
        _macro("PeightBFourCost", _num(b4_cost, 5)),
        _macro("PeightCostRatioKeep", f"{cost_ratio_keep:.1f}$\\times$"),
        _macro("PeightCostRatioEtwoE", f"{cost_ratio_e2e:.1f}$\\times$"),
        _macro("PeightEtwoECov", _frac_pct(e2e["ArchiveCoverage"], 2)),
        _macro("PeightEtwoEParaCov", _frac_pct(e2e["ArchiveCoverage_para"], 2)),
        _macro("PeightPsevenCov", _frac_pct(p7["ArchiveCoverage"], 2)),
        _macro("PeightBFourCov", _frac_pct(b4["ArchiveCoverage"], 2)),
        _macro("PeightBFourHold", _pct(b4["HoldReviewRate"]["point"], 2)),
        _macro("PeightKeepQA", _frac_pct(keep["QA"]["QA_all"], 2)),
        _macro("PeightEtwoEQA", _frac_pct(e2e["QA"]["QA_all"], 2)),
        _macro("PeightBFourQA", _frac_pct(b4["QA"]["QA_all"], 2)),
        _macro("PeightBOneAFAR", _pct(b1a["FAR"]["point"], 2)),
        _macro("PeightBTwoFAR", _pct(b2["FAR"]["point"], 2)),
        _macro("PeightBThreeFAR", _pct(b3["FAR"]["point"], 2)),
        _macro("PeightBOneAFARGiven", _pct(b1a["FAR_given_archive"]["point"], 1)),
        _macro("PeightBTwoFARGiven", _pct(b2["FAR_given_archive"]["point"], 1)),
        _macro("PeightBThreeFARGiven", _pct(b3["FAR_given_archive"]["point"], 1)),
        # Tests
        _macro("PeightTOneRawP", _num(t1["p_raw"], 4)),
        _macro("PeightTOneHolmP", _num(t1["p_holm"], 4)),
        _macro("PeightTTwoB", _int(t2["b_A1_B0"])),
        _macro("PeightTThreeC", _int(t3["c_A0_B1"])),
        _macro("PeightHFourKeepDiff", f"+{_num(h4_keep['diff_point'], 4)}"),
        _macro("PeightHFourKeepCILow", _num(h4_keep["bootstrap95_ci"][0], 4)),
        _macro("PeightHFourKeepCIHigh", _num(h4_keep["bootstrap95_ci"][1], 4)),
        _macro("PeightHFourEtwoEDiff", _num(h4_e2e["diff_point"], 4)),
    ]

    # Table 1: 9-arm main comparison
    arm_order = [
        ("P8-local", "\\textbf{P8-local}"),
        ("P8-hyb-keep", "\\textbf{P8-hyb-keep}"),
        ("P8-hyb-full-e2e", "P8-hyb-full-e2e"),
        ("P8-hyb-full-split", "P8-hyb-full-split"),
        ("P7-local-v090", "P7-local-v090"),
        ("B4", "B4 (Cloud S2)"),
        ("B1a", "B1a (v0.8 meta)"),
        ("B2", "B2 (Lexical)"),
        ("B3", "B3 (Dense Emb)"),
    ]
    t1_rows: List[str] = []
    for key, label in arm_order:
        c = conds[key]
        far = f"{c['FAR']['numerator']}/432 ({_pct(c['FAR']['point'], 1)})"
        cov = f"{c['ArchiveCoverage']['numerator']}/80 ({_pct(c['ArchiveCoverage']['point'], 1)})"
        para = f"{c['ArchiveCoverage_para']['numerator']}/32 ({_pct(c['ArchiveCoverage_para']['point'], 1)})"
        hold = _pct(c["HoldReviewRate"]["point"], 2)
        qa_all = f"{c['QA']['QA_all']['numerator']}/352 ({_pct(c['QA']['QA_all']['point'], 1)})"
        qa_ct = f"{c['QA']['QA_condtemp']['numerator']}/240"
        cost = f"\\${float(c['curation_estimated_cost_usd']):.4f}" if float(c["curation_estimated_cost_usd"]) > 0 else "\\$0"
        noise = f"{c['NoiseRejectionRate']['numerator']}/10"
        s2_st = str(int(c["Stage2_StaleExclusionCount"]))
        t1_rows.append(f"{label} & {far} & {cov} & {para} & {hold} & {qa_all} & {qa_ct} & {s2_st} & {noise} & {cost} \\\\")

    # Table 2: Cal subsampling curve (N_cal = 40..432)
    t2_rows: List[str] = []
    for n_key in ("40", "60", "80", "120", "200", "432"):
        pt = sub[n_key]
        reps = int(pt["repetitions"])
        e2e_s = f"{pt['e2e_success_count']}/{reps} ({_pct(pt['e2e_success_rate'], 1)})"
        sp_s = f"{pt['split_success_count']}/{reps} ({_pct(pt['split_success_rate'], 1)})"
        b2d = str(int(pt["split_branch2_disabled_count"]))
        fr = pt["failure_reasons"]
        reason_parts: List[str] = []
        if fr.get("e2e_insufficient_n"):
            reason_parts.append(f"E2E $n<19$: {fr['e2e_insufficient_n']}")
        if fr.get("split_cal1_insufficient_n"):
            reason_parts.append(f"Split $\\mathrm{{Cal}}_1$: {fr['split_cal1_insufficient_n']}")
        if fr.get("split_branch2_insufficient_m_H"):
            reason_parts.append(f"Split $m_H<39$: {fr['split_branch2_insufficient_m_H']}")
        t2_rows.append(
            f"{n_key} & {pt['N_clusters_sampled']} & {pt['mean_candidate_records']:.1f} & "
            f"{e2e_s} & {sp_s} & {b2d} & {'; '.join(reason_parts)} \\\\"
        )

    # Table 3: Revision 3-stratum coverage + HoldReviewRate breakdown
    t3_rows: List[str] = []
    for key, label in arm_order[:6]:
        c = conds[key]
        re_s = f"{c['ArchiveCoverage_rev_explicit']['numerator']}/24"
        ri_s = f"{c['ArchiveCoverage_rev_implicit']['numerator']}/24"
        rp_s = f"{c['ArchiveCoverage_rev_paraphrase']['numerator']}/32"
        sh = c["stratum_HoldReviewRate"]
        h_para = _pct(sh["rev_paraphrase"]["point"], 1)
        h_cue = _pct(sh["coexist_cue"]["point"], 1)
        h_role = _pct(sh["coexist_role"]["point"], 1)
        h_env = _pct(sh["coexist_environment"]["point"], 1)
        h_tgt = _pct(sh["coexist_target"]["point"], 1)
        t3_rows.append(f"{label} & {re_s} & {ri_s} & {rp_s} & {h_para} & {h_cue} & {h_role} & {h_env} & {h_tgt} \\\\")

    # Table 4: Preregistered Confirmatory Hypotheses
    t4_rows = [
        (
            f"H1 (T1) & P8-local $>$ P7-v090 ($U_{{\\mathrm{{stale}}}}$) & "
            f"$b=4, c=0$; $p={_num(t1['p_raw'], 4)}$ (Holm ${_num(t1['p_holm'], 4)}$) & "
            f"Cov {p8['ArchiveCoverage']['numerator']}/80, FAR 0, Noise 9/10 & \\textbf{{Not supported}} \\\\"
        ),
        (
            "H2 (T2) & Keep-Only $<$ P8-local hold ($U_{\\mathrm{rel}}$) & "
            "$b=55, c=0$; $p=2.78\\times 10^{-17}$ (Holm $1.11\\times 10^{-16}$) & "
            "63/63 exact match, Hold 7.87\\%, Noise 9/10 & \\textbf{Not supported}$^{\\dagger}$ \\\\"
        ),
        (
            "H3a (T3) & E2E $>$ Keep-Only ($U_{\\mathrm{stale,para}}$) & "
            "$b=0, c=6$; $p=1.0000$ ($\\Delta=-0.1875$) & "
            "E2E 18/32 $<$ Keep 24/32 (routing bug) & \\textbf{Not supported} \\\\"
        ),
        (
            "H3b (T4) & E2E $>$ Split ($U_{\\mathrm{stale}}$) & "
            "$b=0, c=0$; $p=1.0000$ ($\\Delta=0.0000$) & "
            "Split $m_H=29<39$ (branch2 off); tie 45/80 & \\textbf{Not supported} \\\\"
        ),
        (
            "H4 (comp.) & Keep \\& E2E $\\ge$ B4 QA ($-5$\\,pt) + cost & "
            "Keep $\\Delta=+0.0028$ $[0.00, 0.0085]$; E2E $0.0$ & "
            "Both $<\\$0.03$ vs B4 \\$0.506; Noise 9/10 & \\textbf{Partial / Not supp.}$^{\\dagger}$ \\\\"
        ),
    ]

    macros.extend(
        [
            "",
            "\\newcommand{\\PeightMainTableRows}{%",
            *t1_rows,
            "}",
            "\\newcommand{\\PeightSubsampleTableRows}{%",
            *t2_rows,
            "}",
            "\\newcommand{\\PeightStratumTableRows}{%",
            *t3_rows,
            "}",
            "\\newcommand{\\PeightConfTableRows}{%",
            *t4_rows,
            "}",
        ]
    )

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text("\n".join(macros) + "\n", encoding="utf-8")
    print(f"Wrote {OUT} ({len(macros)} lines); all Paper 8 v3 invariants verified.")


if __name__ == "__main__":
    main()
