# -*- coding: utf-8 -*-
"""LongMemEval の 2 条件を質問単位でペア比較する（McNemar 正確検定 + Clopper-Pearson CI）。

使い方:
    py experiments/compare_longmemeval_conditions.py experiments/longmemeval_68_systemone.json experiments/longmemeval_68_rule_qa.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from systemone_pathfinder.stats import clopper_pearson_ci, mcnemar_exact_test  # noqa: E402

_BINARY_METRICS = ("latest_evidence_kept", "qa_correct")


def load(path: Path) -> Tuple[Dict[str, Any], Dict[str, Dict[str, Any]]]:
    """結果 JSON を読み、要約と question_id -> 行の辞書を返す。"""
    payload = json.loads(path.read_text(encoding="utf-8"))
    rows = payload.get("instances") or []
    return payload.get("summary", {}), {r["question_id"]: r for r in rows}


def main(argv: list[str] | None = None) -> int:
    """CLI エントリーポイント。"""
    parser = argparse.ArgumentParser(description="Paired comparison of two LongMemEval condition files")
    parser.add_argument("a", type=Path)
    parser.add_argument("b", type=Path)
    args = parser.parse_args(argv)

    sa, ra = load(args.a)
    sb, rb = load(args.b)
    common = [qid for qid in ra if qid in rb]
    if not common:
        raise SystemExit("no common question ids")
    print(
        f"A: {args.a.name} (provider={sa.get('provider')}, keep_thr={sa.get('keep_threshold')})"
        f"  B: {args.b.name} (provider={sb.get('provider')}, keep_thr={sb.get('keep_threshold')})"
        f"  n_paired={len(common)}"
    )
    for key in ("mean_reduction_ratio", "mean_api_calls"):
        if key in sa:
            print(f"  {key}: A={sa[key]} B={sb.get(key)}")
    for metric in _BINARY_METRICS:
        if metric not in ra[common[0]] or metric not in rb[common[0]]:
            continue
        a = [bool(ra[q][metric]) for q in common]
        b = [bool(rb[q][metric]) for q in common]
        ca = clopper_pearson_ci(sum(a), len(a))
        cb = clopper_pearson_ci(sum(b), len(b))
        m = mcnemar_exact_test(a, b)
        print(
            f"  {metric}: A={sum(a) / len(a):.4f} [{ca[0]:.3f},{ca[1]:.3f}]"
            f"  B={sum(b) / len(b):.4f} [{cb[0]:.3f},{cb[1]:.3f}]"
            f"  McNemar p={m['p_value']:.4g} (A_only={m['a_only']:.0f}, B_only={m['b_only']:.0f})"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
