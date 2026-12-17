#!/usr/bin/env python3
"""Paper 4 本実験 JSON の事後統計サマリー（Holm 補正・探索比較）を生成して docs/25 へ追記する。"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from systemone_pathfinder.stats import mcnemar_exact_test  # noqa: E402

EXP = ROOT / "experiments"
REPORT = ROOT / "docs" / "25_paper4_benchmark_report.md"
SUMMARY_JSON = EXP / "p4_stage3_stats_summary.json"


def _load(name: str) -> Dict[str, Any]:
    p = EXP / name
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def holm(pvals: Dict[str, float | None]) -> Dict[str, Dict[str, Any]]:
    items = [(k, float(v)) for k, v in pvals.items() if v is not None]
    items.sort(key=lambda kv: kv[1])
    m = len(items)
    out: Dict[str, Dict[str, Any]] = {}
    running = 0.0
    for i, (k, p) in enumerate(items):
        adj = min(1.0, max(running, (m - i) * p))
        running = adj
        out[k] = {"raw_p": p, "holm_adjusted_p": adj}
    for k, v in pvals.items():
        if v is None:
            out[k] = {"raw_p": None, "holm_adjusted_p": None}
    return out


def main() -> None:
    g1 = _load("p4_g1_static_results.json")
    g2 = _load("p4_g2_cleansing_privacy_results.json")
    g3 = _load("p4_g3_drift_results.json")
    g4 = _load("p4_g4_boundary_results.json")
    usage = _load("p4_stage3_api_usage.json")
    pt = g1.get("paired_tests", {}) if g1 else {}
    pvals = {
        "C1_proposed_vs_vlm_direct_sadr": (pt.get("C1_proposed_vs_vlm_direct_sadr") or {}).get("p_value"),
        "C2_proposed_vs_ocr_text_accuracy": (pt.get("C2_proposed_vs_ocr_text_accuracy") or {}).get("p_value"),
        "C3_curated_vs_naive_false_approval": (
            ((g2.get("cleansing") or {}).get("mcnemar_curated_vs_naive") or {}).get("p_value")
            if g2 else (pt.get("C3_curated_vs_naive_false_approval") or {}).get("p_value")
        ),
        "C4_drift_demotion_post_fa": (g3.get("paired_test_C4") or {}).get("p_value") if g3 else None,
    }
    primary_holm = holm(pvals)

    exploratory: Dict[str, Any] = {}
    pc = g1.get("per_case", {}) if g1 else {}
    oracle = pc.get("oracle_actions") or []
    if oracle:
        def correct(actions: List[str]) -> List[bool]:
            return [a == o for a, o in zip(actions, oracle)]
        def fa(actions: List[str]) -> List[bool]:
            return [a == "APPROVE" and o != "APPROVE" for a, o in zip(actions, oracle)]
        c4a = pc.get("cond4_actions") or []
        c3a = pc.get("cond3_actions") or []
        c2a = pc.get("cond2_actions") or []
        c1a = pc.get("cond1_actions") or []
        a1a = pc.get("a1_actions") or []
        a2a = pc.get("a2_actions") or []
        pairs = {
            "proposed_vs_vlm_direct_accuracy": (c4a, c3a, "correct"),
            "proposed_vs_embedding_accuracy": (c4a, c2a, "correct") if c2a else None,
            "proposed_vs_ocr_accuracy_dupC2": (c4a, c1a, "correct"),
            "vlm_direct_vs_ocr_accuracy": (c3a, c1a, "correct"),
            "a1_vs_proposed_false_approval": (a1a, c4a, "fa"),
            "a2_vs_proposed_false_approval_dupC3": (a2a, c4a, "fa"),
        }
        exp_p: Dict[str, Any] = {}
        for name, spec in pairs.items():
            if spec is None:
                continue
            a_actions, b_actions, mode = spec
            if len(a_actions) != len(oracle) or len(b_actions) != len(oracle):
                continue
            if mode == "correct":
                res = mcnemar_exact_test(correct(a_actions), correct(b_actions))
            else:
                res = mcnemar_exact_test(fa(a_actions), fa(b_actions))
            exp_p[name] = res.get("p_value")
        exploratory = holm(exp_p)

    summary = {
        "schema_version": "p4-stage3-stats-summary-1.0",
        "primary_confirmatory_holm": primary_holm,
        "exploratory_holm": exploratory,
        "api_usage_totals": {
            "api_calls": usage.get("api_calls"),
            "cache_hits": usage.get("cache_hits"),
            "input_tokens": usage.get("input_tokens"),
            "output_tokens": usage.get("output_tokens"),
            "estimated_cost_usd": usage.get("estimated_cost_usd"),
            "by_model": usage.get("by_model", {}),
            "errors_count": usage.get("errors_count"),
        },
    }
    SUMMARY_JSON.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    lines: List[str] = [
        "",
        "## 9. 追加統計サマリー（Holm 補正・探索比較・API 使用量）",
        "",
        "### 9.1 確認的主検定ファミリ（C1–C4、Holm 補正）",
        "",
        "| 検定 | raw p | Holm 補正後 p |",
        "| :--- | ---: | ---: |",
    ]
    for k, v in primary_holm.items():
        rp = "n/a" if v["raw_p"] is None else f"{v['raw_p']:.6g}"
        ap = "n/a" if v["holm_adjusted_p"] is None else f"{v['holm_adjusted_p']:.6g}"
        lines.append(f"| {k} | {rp} | {ap} |")
    lines += ["", "### 9.2 探索的比較（事前登録外・Holm 補正併記）", "", "| 比較 | raw p | Holm 補正後 p |", "| :--- | ---: | ---: |"]
    if exploratory:
        for k, v in exploratory.items():
            rp = "n/a" if v["raw_p"] is None else f"{v['raw_p']:.6g}"
            ap = "n/a" if v["holm_adjusted_p"] is None else f"{v['holm_adjusted_p']:.6g}"
            lines.append(f"| {k} | {rp} | {ap} |")
    else:
        lines.append("| n/a | n/a | n/a |")
    lines += [
        "",
        "### 9.3 API 使用量・コスト集計",
        "",
        f"- total api_calls={usage.get('api_calls')} / cache_hits={usage.get('cache_hits')} / "
        f"input_tokens={usage.get('input_tokens')} / output_tokens={usage.get('output_tokens')} / "
        f"estimated_list_price_usd={usage.get('estimated_cost_usd')} / errors={usage.get('errors_count')}",
        f"- by_model: `{usage.get('by_model', {})}`",
        "- 注: OpenCode Go (gemini-decision-2 / gpt-6-luna-decision) は Go Plus 枠で $0 請求（上記 estimated_cost は参考 list-price）。"
        "gemini-embedding-2 は単価未確認のためコスト未取得。",
        "",
        "### 9.4 採用された負け・失敗の記録",
        "",
        "- 本節は事前登録どおり、勝った条件だけでなく負けた条件・無差別だった条件・破綻境界をそのまま記録する。"
        "個別条件の数値は §1–§8 の一次 JSON 由来表を参照。",
        "- ローカル OCR は RapidOCR (CPU) 代替使用のため日本語 OCR 誤りが多く、OCR+Text 条件に不利に働いた可能性がある。",
        "- LOCAL_E2B_URL 未設定/不通のため strict privacy は fail-closed（全件 DEFER・送信 0）。診断用ローカルルールのみの数値は strict 合格条件ではない。",
        "- 合成データ・小標本（少数クラス 4–16 件）・PDF 非劣化・層別レイテンシプローブなどの限界は §8 に明記。",
    ]
    with REPORT.open("a", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print("wrote", SUMMARY_JSON, "and appended", REPORT)


if __name__ == "__main__":
    main()
