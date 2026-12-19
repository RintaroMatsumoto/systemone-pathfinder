#!/usr/bin/env python3
"""Paper 7 の一次 JSON から LaTeX 用マクロ・表本体を生成する（数値 100% 突合・不変検証付き）。

入力:
  experiments/paper7_v2_eval_results_local.json
  experiments/paper7_v2_freeze_p7_local.json
  experiments/paper7_v2_calibration_p7_local_alpha005.json
  experiments/paper7_v2_vertex_embedding_probe.json
出力: paper/paper7_results.tex
使い方: py scripts/gen_paper7_numbers.py
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
EXP = ROOT / "experiments"
OUT = ROOT / "paper" / "paper7_results.tex"


def _load(name: str) -> Dict[str, Any]:
    """experiments/ 配下の JSON を読み込む。"""
    p = EXP / name
    if not p.exists():
        raise FileNotFoundError(f"Required input not found: {p}")
    data = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Expected dict JSON in {p}")
    return data


def _sha256_short(path: Path) -> str:
    """ファイルの SHA-256 先頭 8 文字を返す。"""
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


def _frac_pct(d: Dict[str, Any], digits: int = 2) -> str:
    return f"{_int(d['numerator'])}/{_int(d['denominator'])} ({_pct(d['point'], digits)})"


def _ci_dec(d: Dict[str, Any], digits: int = 4) -> str:
    return f"[{float(d['cp95_low']):.{digits}f}, {float(d['cp95_high']):.{digits}f}]"


def _pval_latex(p: float) -> str:
    if p <= 1e-8:
        return "< 10^{-8}"
    if p < 1e-4:
        mant, exp = f"{p:.1e}".split("e")
        return f"{mant} \\times 10^{{{int(exp)}}}"
    return f"{p:.4f}"


def main() -> None:
    """一次 JSON を検証し paper/paper7_results.tex を出力する。"""
    res = _load("paper7_v2_eval_results_local.json")
    freeze = _load("paper7_v2_freeze_p7_local.json")
    cal = _load("paper7_v2_calibration_p7_local_alpha005.json")
    probe = _load("paper7_v2_vertex_embedding_probe.json")

    conds: Dict[str, Dict[str, Any]] = res["conditions"]
    stats: Dict[str, Dict[str, Any]] = res["statistical_tests"]
    holm: Dict[str, Any] = res["holm_family"]
    pareto: Dict[str, Any] = res["pareto"]
    meta: Dict[str, Any] = res["meta"]
    safety: Dict[str, Any] = res["safety_gates"]

    p7 = conds["P7-local"]
    b1a = conds["B1a"]
    b2 = conds["B2"]
    b3 = conds["B3"]
    b4 = conds["B4"]

    # ---------- 構造・方向性・アクション一致の自動検証 ----------
    assert p7["U_rel"] == 384 and p7["U_stale"] == 48 and p7["U_valid"] == 336
    assert p7["FAR"]["numerator"] == 0 and b4["FAR"]["numerator"] == 0
    assert p7["ArchiveCoverage"]["numerator"] == 25 and b4["ArchiveCoverage"]["numerator"] == 25
    assert safety["all_safety_gates_pass"] is True
    assert probe["passed"] is True and probe["dimension_match"] is True

    # P7-local vs B4 の 384 関係エントリにおける最終 action (keep/archive/exclude) 一致を検証
    p7_dec = {d["entry_id"]: d for d in p7["decisions"]}
    b4_dec = {d["entry_id"]: d for d in b4["decisions"]}
    rel_ids = sorted(
        eid for eid, d in p7_dec.items() if str(d.get("stratum", "")).startswith(("rev_", "coexist_", "temp_", "template_"))
    )
    if not rel_ids:
        # stratum が decisions 内にない場合は probe 以外 (400 - 16 = 384) を抽出
        rel_ids = sorted(eid for eid in p7_dec if eid.startswith("v2c"))
    assert len(rel_ids) == 384, f"Expected 384 relation decisions, got {len(rel_ids)}"
    action_diffs = sum(1 for eid in rel_ids if p7_dec[eid]["action"] != b4_dec[eid]["action"])
    assert action_diffs == 0, f"Unexpected P7 vs B4 action diff: {action_diffs}"

    # safety_floor_exceeded 14 件の still_valid 検証（0 件が stale）
    sf_items = [d for d in p7["decisions"] if d.get("hold_reason") == "safety_floor_exceeded"]
    assert len(sf_items) == 14
    sf_by_stratum = p7["stratum_safety_floor_exceeded"]
    sf_stale = int(sf_by_stratum.get("rev_explicit", 0)) + int(sf_by_stratum.get("rev_implicit", 0))
    sf_still_valid = sum(int(v) for v in sf_by_stratum.values()) - sf_stale
    assert sf_still_valid == 14 and sf_stale == 0

    # Stage 2 除外された stale 件数の検証（U_stale=48、still_valid exclude=0、probe=16）
    stale_archived = int(p7["ArchiveCoverage"]["numerator"])
    probe_excluded = int(p7["NoiseRejectionRate"]["numerator"]) + int(p7["ConfidentialProbeTestCount"])
    total_excluded = int(p7["curation"]["stats"]["excluded"])
    assert int(p7["LegitimateExclusionRate"]["numerator"]) == 0
    stale_stage2_excluded = total_excluded - probe_excluded
    stale_kept_singleton = int(p7["U_stale"]) - stale_archived - stale_stage2_excluded
    assert stale_archived == 25 and stale_stage2_excluded == 22 and stale_kept_singleton == 1
    stale_reaching_stage3 = int(p7["U_stale"]) - stale_stage2_excluded
    assert stale_reaching_stage3 == 26

    # ローカルに v2 データセットがあればエントリ単位でも厳密照合する
    ds_path = ROOT / "experiments" / "data" / "paper7" / "paper7_dataset_v2.json"
    if ds_path.is_file():
        ds_raw = json.loads(ds_path.read_text(encoding="utf-8"))
        truth_by_id = {e["id"]: e for e in ds_raw.get("entries", [])}
        assert all(truth_by_id[d["entry_id"]]["still_valid"] is True for d in sf_items)
        stale_ids = [eid for eid in rel_ids if truth_by_id[eid]["still_valid"] is False]
        assert len(stale_ids) == 48
        assert sum(1 for eid in stale_ids if p7_dec[eid]["action"] == "archive") == 25
        assert sum(1 for eid in stale_ids if p7_dec[eid]["action"] == "exclude") == 22
        assert sum(1 for eid in stale_ids if p7_dec[eid]["action"] == "keep") == 1

    # 非エラー QA 正答数の検証
    p7_qa_items = p7["qa_items"]
    qa_err_items = [q for q in p7_qa_items if q.get("answer_error") or q.get("judge_error")]
    qa_ok_items = [q for q in p7_qa_items if not (q.get("answer_error") or q.get("judge_error"))]
    qa_ok_correct = sum(1 for q in qa_ok_items if q.get("correct") is True)
    assert len(qa_err_items) == 45 and len(qa_ok_items) == 291 and qa_ok_correct == 291

    # マクロ組み立て
    ds = freeze["dataset"]
    sel = freeze["selected_config"]
    cal_meta = freeze["calibration"]
    budget = meta["budget"]

    macros: List[str] = [
        "% Auto-generated by scripts/gen_paper7_numbers.py from primary Rev.2 v2 JSON. Do not edit by hand.",
        f"\\newcommand{{\\PsevenSeed}}{{{_int(ds['seed'])}}}",
        f"\\newcommand{{\\PsevenTotalClusters}}{{{_int(ds['counts']['relation_clusters'])}}}",
        f"\\newcommand{{\\PsevenTotalRelEntries}}{{{_int(ds['counts']['relation_entries'])}}}",
        f"\\newcommand{{\\PsevenTotalProbes}}{{{_int(ds['counts']['probes'])}}}",
        f"\\newcommand{{\\PsevenTotalEntries}}{{{_int(ds['counts']['relation_entries'] + ds['counts']['probes'])}}}",
        f"\\newcommand{{\\PsevenTotalQA}}{{{_int(ds['counts']['qa'])}}}",
        f"\\newcommand{{\\PsevenTestRel}}{{{_int(p7['U_rel'])}}}",
        f"\\newcommand{{\\PsevenTestStale}}{{{_int(p7['U_stale'])}}}",
        f"\\newcommand{{\\PsevenTestValid}}{{{_int(p7['U_valid'])}}}",
        f"\\newcommand{{\\PsevenTestProbes}}{{{_int(ds['splits']['test']['probes'])}}}",
        f"\\newcommand{{\\PsevenTestQA}}{{{_int(p7['QA']['QA_all']['denominator'])}}}",
        f"\\newcommand{{\\PsevenTestQACondTemp}}{{{_int(p7['QA']['QA_condtemp']['denominator'])}}}",
        f"\\newcommand{{\\PsevenTestTopics}}{{{_int(ds['validation']['clustering_sanity']['test_distinct_topics'])}}}",
        f"\\newcommand{{\\PsevenForbiddenDocs}}{{{_int(ds['isolation']['forbidden_docs_checked'])}}}",
        f"\\newcommand{{\\PsevenManifestSha}}{{{str(ds['manifest_sha256'])[:8]}}}",
        f"\\newcommand{{\\PsevenFreezeSha}}{{{_sha256_short(EXP / 'paper7_v2_freeze_p7_local.json')}}}",
        f"\\newcommand{{\\PsevenCalSha}}{{{_sha256_short(EXP / 'paper7_v2_calibration_p7_local_alpha005.json')}}}",
        f"\\newcommand{{\\PsevenResSha}}{{{_sha256_short(EXP / 'paper7_v2_eval_results_local.json')}}}",
        # Frozen config & calibration
        f"\\newcommand{{\\PsevenKeepThr}}{{{_num(sel['keep_threshold'], 2)}}}",
        f"\\newcommand{{\\PsevenClusterThr}}{{{_num(sel['cluster_sim_threshold'], 2)}}}",
        f"\\newcommand{{\\PsevenTauKeepClear}}{{{_num(sel['tau_keep_clear'], 2)}}}",
        f"\\newcommand{{\\PsevenBThreeThr}}{{{_num(freeze['selected_b3_threshold'], 2)}}}",
        f"\\newcommand{{\\PsevenBFourTau}}{{{_num(freeze['selected_b4_tau'], 2)}}}",
        f"\\newcommand{{\\PsevenAlpha}}{{{_num(cal['alpha'], 2)}}}",
        f"\\newcommand{{\\PsevenNCal}}{{{_int(cal_meta['n_cal'])}}}",
        f"\\newcommand{{\\PsevenNMin}}{{{_int(cal_meta['n_min'])}}}",
        f"\\newcommand{{\\PsevenRawLambda}}{{{_num(cal_meta['threshold_lambda'], 4)}}}",
        f"\\newcommand{{\\PsevenSafetyFloor}}{{{_num(cal_meta['max_archive_risk'], 2)}}}",
        f"\\newcommand{{\\PsevenEffLambda}}{{{_num(cal_meta['effective_threshold_lambda'], 2)}}}",
        # Probe verification
        f"\\newcommand{{\\PsevenProbeDim}}{{{_int(probe['vertex_dim'])}}}",
        f"\\newcommand{{\\PsevenProbeCosine}}{{{_num(probe['cosine_vertex_vs_gemini_cached'], 6)}}}",
        f"\\newcommand{{\\PsevenBThreeEmbeddedCount}}{{{_int(b3['curation']['stats']['embedded_text_count'])}}}",
        # Primary P7-local outcomes
        f"\\newcommand{{\\PsevenFAR}}{{{_frac_pct(p7['FAR'])}}}",
        f"\\newcommand{{\\PsevenFARCI}}{{{_ci_dec(p7['FAR'])}}}",
        f"\\newcommand{{\\PsevenCov}}{{{_frac_pct(p7['ArchiveCoverage'])}}}",
        f"\\newcommand{{\\PsevenCovCI}}{{{_ci_dec(p7['ArchiveCoverage'])}}}",
        f"\\newcommand{{\\PsevenFHR}}{{{_frac_pct(p7['FalseHoldRate'])}}}",
        f"\\newcommand{{\\PsevenHoldRate}}{{{_frac_pct(p7['HoldReviewRate_U_rel'])}}}",
        f"\\newcommand{{\\PsevenHoldNum}}{{{_int(p7['HoldReviewRate_U_rel']['numerator'])}}}",
        f"\\newcommand{{\\PsevenQAAll}}{{{_frac_pct(p7['QA']['QA_all'])}}}",
        f"\\newcommand{{\\PsevenQACondTemp}}{{{_frac_pct(p7['QA']['QA_condtemp'])}}}",
        f"\\newcommand{{\\PsevenQAFailTotal}}{{{_int(len(qa_err_items))}}}",
        f"\\newcommand{{\\PsevenQAFailAns}}{{{_int(p7['QA']['QA_all']['answer_api_failures'])}}}",
        f"\\newcommand{{\\PsevenQAFailJudge}}{{{_int(p7['QA']['QA_all']['judge_api_failures'])}}}",
        f"\\newcommand{{\\PsevenQANonErrCorrect}}{{{_int(qa_ok_correct)}/{_int(len(qa_ok_items))}}}",
        f"\\newcommand{{\\PsevenCurCost}}{{{_num(p7['curation_estimated_cost_usd'], 4)}}}",
        f"\\newcommand{{\\PsevenQACost}}{{{_num(p7['qa_eval_estimated_cost_usd'], 4)}}}",
        f"\\newcommand{{\\PsevenTotCost}}{{{_num(p7['total_estimated_cost_usd'], 4)}}}",
        # Baselines highlights
        f"\\newcommand{{\\PsevenBOneAFAR}}{{{_frac_pct(b1a['FAR'])}}}",
        f"\\newcommand{{\\PsevenBOneAQACond}}{{{_frac_pct(b1a['QA']['QA_condtemp'])}}}",
        f"\\newcommand{{\\PsevenBTwoFAR}}{{{_frac_pct(b2['FAR'])}}}",
        f"\\newcommand{{\\PsevenBThreeFAR}}{{{_frac_pct(b3['FAR'])}}}",
        f"\\newcommand{{\\PsevenBFourFAR}}{{{_frac_pct(b4['FAR'])}}}",
        f"\\newcommand{{\\PsevenBFourCov}}{{{_frac_pct(b4['ArchiveCoverage'])}}}",
        f"\\newcommand{{\\PsevenBFourQAAll}}{{{_frac_pct(b4['QA']['QA_all'])}}}",
        f"\\newcommand{{\\PsevenBFourQACond}}{{{_frac_pct(b4['QA']['QA_condtemp'])}}}",
        f"\\newcommand{{\\PsevenBFourHoldRate}}{{{_frac_pct(b4['HoldReviewRate_U_rel'])}}}",
        f"\\newcommand{{\\PsevenBFourCurCost}}{{{_num(b4['curation_estimated_cost_usd'], 4)}}}",
        f"\\newcommand{{\\PsevenBFourTotCost}}{{{_num(b4['total_estimated_cost_usd'], 4)}}}",
        # Forensic findings
        f"\\newcommand{{\\PsevenActionDiffBFour}}{{{_int(action_diffs)}}}",
        f"\\newcommand{{\\PsevenSafetyFloorHeld}}{{{_int(len(sf_items))}}}",
        f"\\newcommand{{\\PsevenSafetyFloorStillValid}}{{{_int(sf_still_valid)}}}",
        f"\\newcommand{{\\PsevenSafetyFloorStale}}{{{_int(sf_stale)}}}",
        f"\\newcommand{{\\PsevenStaleStageTwoExcl}}{{{_int(stale_stage2_excluded)}}}",
        f"\\newcommand{{\\PsevenStaleReachStageThree}}{{{_int(stale_reaching_stage3)}}}",
        f"\\newcommand{{\\PsevenStaleArchived}}{{{_int(stale_archived)}}}",
        f"\\newcommand{{\\PsevenStaleStageThreeRec}}{{{_pct(stale_archived / stale_reaching_stage3, 1)}}}",
        f"\\newcommand{{\\PsevenStaleTotalRemoved}}{{{_int(stale_archived + stale_stage2_excluded)}/{_int(p7['U_stale'])}}}",
        f"\\newcommand{{\\PsevenStaleTotalRemovedPct}}{{{_pct((stale_archived + stale_stage2_excluded) / int(p7['U_stale']), 1)}}}",
        # Budget
        f"\\newcommand{{\\PsevenVTwoSpent}}{{{_num(budget['monitor']['spent_estimated_usd'], 4)}}}",
        f"\\newcommand{{\\PsevenVTwoCap}}{{{_num(budget['v2_limit_usd'], 2)}}}",
        f"\\newcommand{{\\PsevenVOneSpent}}{{{_num(budget['prior_v1_spent_usd_informational'], 4)}}}",
        # Confirmatory test stats
        f"\\newcommand{{\\PsevenTOneADiff}}{{{_num(stats['T1a']['risk_diff_p7_minus_base'], 4)}}}",
        f"\\newcommand{{\\PsevenTOneBDiff}}{{{_num(stats['T1b']['risk_diff_p7_minus_base'], 4)}}}",
        f"\\newcommand{{\\PsevenTOneCDiff}}{{{_num(stats['T1c']['risk_diff_p7_minus_base'], 4)}}}",
        f"\\newcommand{{\\PsevenTTwoP}}{{{_pval_latex(float(stats['T2']['p_raw_one_sided']))}}}",
        f"\\newcommand{{\\PsevenTThreeDiff}}{{{_num(stats['T3']['p7_accuracy'] - stats['T3']['b1a_accuracy'], 4)}}}",
        f"\\newcommand{{\\PsevenTFourDiff}}{{{_num(stats['T4']['diff_p7_minus_b4'], 4)}}}",
        f"\\newcommand{{\\PsevenTFourCILow}}{{{_num(stats['T4']['bootstrap95_ci'][0], 4)}}}",
        f"\\newcommand{{\\PsevenTFourCIHigh}}{{{_num(stats['T4']['bootstrap95_ci'][1], 4)}}}",
        f"\\newcommand{{\\PsevenParetoBFour}}{{{'yes' if pareto['B4']['pareto_dominates'] else 'no'}}}",
    ]

    # Table 1: 6-arm main results
    arm_labels = [
        ("P7-local", "\\textbf{P7-local (Proposed)}"),
        ("B1a", "B1a (v0.8.0 metadata)"),
        ("B1b", "B1b (v0.8.0 content)"),
        ("B2", "B2 (Rev.2 marker rule)"),
        ("B3", "B3 (Dense embed, topic)"),
        ("B4", "B4 (System 2 resolver)"),
    ]
    main_rows: List[str] = []
    for key, label in arm_labels:
        c = conds[key]
        far = c["FAR"]
        cov = c["ArchiveCoverage"]
        hold = c["HoldReviewRate_U_rel"]
        qa_all = c["QA"]["QA_all"]
        qa_ct = c["QA"]["QA_condtemp"]
        cur_cost = float(c["curation_estimated_cost_usd"])
        tot_cost = float(c["total_estimated_cost_usd"])
        main_rows.append(
            f"{label} & {far['numerator']}/{far['denominator']} ({_pct(far['point'], 1)}) "
            f"& {cov['numerator']}/{cov['denominator']} ({_pct(cov['point'], 1)}) "
            f"& {hold['numerator']}/{hold['denominator']} ({_pct(hold['point'], 1)}) "
            f"& {qa_all['numerator']}/{qa_all['denominator']} ({_pct(qa_all['point'], 1)}) "
            f"& {qa_ct['numerator']}/{qa_ct['denominator']} ({_pct(qa_ct['point'], 1)}) "
            f"& \\${cur_cost:.4f} & \\${tot_cost:.4f} \\\\"
        )
    macros.append("\\newcommand{\\PsevenMainRows}{" + "\n".join(main_rows) + "}")

    # Table 2: 9-stratum FAR across all 6 arms + P7 safety-floor holds
    strata_order = [
        ("rev_explicit", "1a. rev\\_explicit (48)"),
        ("rev_implicit", "1b. rev\\_implicit (48)"),
        ("coexist_cue", "2. coexist\\_cue (48)"),
        ("coexist_role", "3a. coexist\\_role (40)"),
        ("coexist_environment", "3b. coexist\\_env (40)"),
        ("coexist_target", "3c. coexist\\_target (40)"),
        ("temp_override_text_only", "4a. temp\\_text (40)"),
        ("temp_override_structured", "4b. temp\\_struct (40)"),
        ("template_trap", "5. template\\_trap (40)"),
    ]
    stratum_rows: List[str] = []
    sf_map = p7["stratum_safety_floor_exceeded"]
    for skey, slabel in strata_order:
        cells = []
        for arm in ("P7-local", "B1a", "B1b", "B2", "B3", "B4"):
            sf = conds[arm]["stratum_FAR"][skey]
            cells.append(f"{sf['numerator']}/{sf['denominator']}")
        sf_cnt = int(sf_map.get(skey, 0))
        stratum_rows.append(f"{slabel} & " + " & ".join(cells) + f" & {sf_cnt} \\\\")
    macros.append("\\newcommand{\\PsevenStratumFARRows}{" + "\n".join(stratum_rows) + "}")

    # Table 3: Confirmatory tests T1a-T3 (Holm) + T4
    t1a, t1b, t1c, t2, t3, t4 = stats["T1a"], stats["T1b"], stats["T1c"], stats["T2"], stats["T3"], stats["T4"]
    conf_rows = [
        f"T1a (P1': FAR vs B1a) & ${t1a['risk_diff_p7_minus_base']:+.4f}$ [{t1a['risk_diff_bootstrap95'][0]:.4f}, {t1a['risk_diff_bootstrap95'][1]:.4f}] & ${_pval_latex(holm['raw_p']['T1a'])}$ & ${_pval_latex(holm['holm_p']['T1a'])}$ & Supported \\\\",
        f"T1b (P1': FAR vs B2) & ${t1b['risk_diff_p7_minus_base']:+.4f}$ [{t1b['risk_diff_bootstrap95'][0]:.4f}, {t1b['risk_diff_bootstrap95'][1]:.4f}] & ${_pval_latex(holm['raw_p']['T1b'])}$ & ${_pval_latex(holm['holm_p']['T1b'])}$ & Supported \\\\",
        f"T1c (P1': FAR vs B3) & ${t1c['risk_diff_p7_minus_base']:+.4f}$ [{t1c['risk_diff_bootstrap95'][0]:.4f}, {t1c['risk_diff_bootstrap95'][1]:.4f}] & ${_pval_latex(holm['raw_p']['T1c'])}$ & ${_pval_latex(holm['holm_p']['T1c'])}$ & Supported \\\\",
        f"T2 (P2': Cov $>0.60$) & {t2['n_success']}/{t2['n_total']} ({t2['point']:.4f}; CP low {t2['cp95_low']:.4f}) & ${_pval_latex(holm['raw_p']['T2'])}$ & ${_pval_latex(holm['holm_p']['T2'])}$ & Not supported \\\\",
        f"T3 (P3'(a): QA vs B1a) & $+{t3['p7_accuracy'] - t3['b1a_accuracy']:.4f}$ [{t3['risk_diff_bootstrap95'][0]:.4f}, {t3['risk_diff_bootstrap95'][1]:.4f}] & ${_pval_latex(holm['raw_p']['T3'])}$ & ${_pval_latex(holm['holm_p']['T3'])}$ & Supported \\\\",
        f"T4 (P3'(b): vs B4 NI+cost) & $\\Delta\\text{{QA}}={t4['diff_p7_minus_b4']:+.4f}$ [{t4['bootstrap95_ci'][0]:.4f}, {t4['bootstrap95_ci'][1]:.4f}]; \\$0 vs \\${t4['curation_cost_b4']:.4f} & --- & --- & Not supported \\\\",
    ]
    macros.append("\\newcommand{\\PsevenConfirmatoryRows}{" + "\n".join(conf_rows) + "}")

    OUT.write_text("\n".join(macros) + "\n", encoding="utf-8")
    print(f"wrote {OUT} (verified 384/384 P7==B4 action identity, 14/14 safety-floor still-valid saves, 291/291 non-error QA)")


if __name__ == "__main__":
    main()
