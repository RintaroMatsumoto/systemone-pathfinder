"""汚染除外済み 5手法比較ベンチマーク（Grep / FTS5 / TF-IDF / System1 Dijkstra / Heuristic BFS）。

査読修正点:
- ベンチマークスクリプト自身・結果 JSON・発信ドラフトを検索対象から完全除外（データリーク防止）。
- 非許容ヒューリスティックの呼称を `system1_astar` から `system1_heuristic_bfs` へ適正化。
- 二値指標 Recall@k のペア比較に McNemar 正確検定、比率に Clopper-Pearson 95% CI を自動付与。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Set

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from systemone_pathfinder.baselines import (
    BruteForceGrepBaseline,
    SQLiteFTS5Baseline,
    TfidfVectorBaseline,
)
from systemone_pathfinder.binary_bayes import ProbabilisticBinarySearch
from systemone_pathfinder.client import SystemOneHttpClient
from systemone_pathfinder.config import load_config
from systemone_pathfinder.heuristics import keyword_overlap_heuristic
from systemone_pathfinder.stats import clopper_pearson_ci, mcnemar_exact_test
from systemone_pathfinder.tree_search import FileSystemTreeAdapter, Pathfinder

# クエリ文や前回結果ログを含む自己汚染ファイル群を検索対象から完全除外する
CONTAMINANT_FILES: Set[str] = {
    "benchmark_all.py",
    "benchmark_suite_v2.py",
    "benchmark_vs_opencode_rag.py",
    "synthetic_verification.py",
    "benchmark_results.json",
    "benchmark_v2_results.json",
    "benchmark_opencode_rag_vs_sys1.json",
    "synthetic_verification_results.json",
    "internal_publication_drafts.md",
    "internal_publication_record.md",
    "internal_publishing_playbook.md",
    "internal_machine_and_vertex_notes.md",
    "06_formal_verification_plan.md",
}


def eval_retrieval_suite(client: SystemOneHttpClient, root: Path) -> Dict[str, Any]:
    """同一の非汚染コーパス・クエリセットで 5 手法を比較する。"""
    cases = [
        ("calibration drift and temperature scaling design", "03_algorithm_catalog.md"),
        ("先行事例と空白地帯の調査レポート", "02_market_and_gap_survey.md"),
        ("HTTP_PROXY をバイパスしてローカル通信するクライアント実装", "client.py"),
        ("逐次確率比検定で探索を早期打ち切りするコード", "sprt.py"),
        ("エントロピー削減量最大の質問を選ぶ探索", "akinator.py"),
        ("Phase 3 の実機ベンチマーク結果と考察", "04_benchmark_report.md"),
    ]

    grep_base = BruteForceGrepBaseline(root, exclude_files=CONTAMINANT_FILES)
    fts_base = SQLiteFTS5Baseline(root, exclude_files=CONTAMINANT_FILES)
    tfidf_base = TfidfVectorBaseline(root, exclude_files=CONTAMINANT_FILES)
    adapter = FileSystemTreeAdapter(root, exclude_files=CONTAMINANT_FILES)

    dijkstra_finder = Pathfinder(
        client=client,
        adapter=adapter,
        temperature=1.0,
        stop_threshold=0.72,
        max_expansions=15,
        scoring_mode="normalized",
    )
    heuristic_bfs_finder = Pathfinder(
        client=client,
        adapter=adapter,
        temperature=1.0,
        stop_threshold=0.72,
        max_expansions=15,
        scoring_mode="normalized",
        heuristic_fn=lambda q, n: keyword_overlap_heuristic(q, n, weight=0.6),
    )

    summary: Dict[str, List[Dict[str, Any]]] = {
        "brute_force_grep": [],
        "sqlite_fts5": [],
        "tfidf_vector_rag": [],
        "system1_dijkstra": [],
        "system1_heuristic_bfs": [],
    }

    for query, expected_name in cases:
        for name, runner in (
            ("brute_force_grep", grep_base),
            ("sqlite_fts5", fts_base),
            ("tfidf_vector_rag", tfidf_base),
        ):
            res = runner.search(query, top_k=3)
            hit_names = [Path(h.path).name for h in res.hits]
            summary[name].append(
                {
                    "query": query,
                    "expected": expected_name,
                    "top1_hit": hit_names[0] if hit_names else "NONE",
                    "recall_at_1": bool(hit_names and hit_names[0] == expected_name),
                    "recall_at_3": expected_name in hit_names,
                    "build_ms": round(res.build_ms, 2),
                    "search_ms": round(res.search_ms, 2),
                }
            )

        for name, finder in (
            ("system1_dijkstra", dijkstra_finder),
            ("system1_heuristic_bfs", heuristic_bfs_finder),
        ):
            res = finder.search(query, root_id=str(root.resolve()), top_k=3)
            hit_names = [t.node.label for t in res.targets]
            summary[name].append(
                {
                    "query": query,
                    "expected": expected_name,
                    "top1_hit": hit_names[0] if hit_names else "NONE",
                    "recall_at_1": bool(hit_names and hit_names[0] == expected_name),
                    "recall_at_3": expected_name in hit_names,
                    "build_ms": 0.0,
                    "search_ms": round(res.total_latency_ms, 1),
                    "expansions": res.expansions,
                    "leaf_checks": res.leaf_checks,
                    "api_calls": res.api_calls,
                }
            )

    agg: Dict[str, Any] = {}
    s1_r1 = [r["recall_at_1"] for r in summary["system1_dijkstra"]]
    for method, rows in summary.items():
        n = len(rows)
        k1 = sum(1 for r in rows if r["recall_at_1"])
        k3 = sum(1 for r in rows if r["recall_at_3"])
        ci1 = clopper_pearson_ci(k1, n)
        ci3 = clopper_pearson_ci(k3, n)
        mcnemar = mcnemar_exact_test(s1_r1, [r["recall_at_1"] for r in rows])
        agg[method] = {
            "recall_at_1": round(k1 / n, 3),
            "recall_at_1_ci95": [round(ci1[0], 3), round(ci1[1], 3)],
            "recall_at_3": round(k3 / n, 3),
            "recall_at_3_ci95": [round(ci3[0], 3), round(ci3[1], 3)],
            "mcnemar_vs_s1_r1_p": round(mcnemar["p_value"], 4),
            "build_ms": rows[0]["build_ms"],
            "avg_search_ms": round(sum(r["search_ms"] for r in rows) / n, 1),
            "avg_expansions": round(sum(r.get("expansions", 0) for r in rows) / n, 2),
            "avg_api_calls": round(sum(r.get("api_calls", 0) for r in rows) / n, 2),
            "details": rows,
        }
    return agg


def eval_monotonic_binary_search(client: SystemOneHttpClient) -> Dict[str, Any]:
    """順序手がかり（レイテンシ推移）が明確な 32 リリース履歴でのベイズ二分探索実証。"""
    items: List[str] = []
    labels: List[str] = []
    target_ver = 19  # 旧実験の偶然一致（中央値直撃）を避け非中央位置で検証
    for idx in range(1, 33):
        labels.append(f"v0.{idx}.0")
        if idx < target_ver:
            items.append(
                f"Release v0.{idx}.0: Standard autoregressive LLM router. "
                f"Average decision latency is {2100 - idx * 15} ms. High token cost."
            )
        elif idx == target_ver:
            items.append(
                f"Release v0.{idx}.0: BREAKING CHANGE - Replaced LLM router with System 1 "
                "Strands Decider E2B. Average decision latency dropped from 1800 ms to 180 ms!"
            )
        else:
            items.append(
                f"Release v0.{idx}.0: Continued using System 1 Strands Decider E2B. "
                f"Average decision latency remains fast around {175 - (idx - target_ver)} ms."
            )

    pbs = ProbabilisticBinarySearch(client=client, error_floor=0.08, stop_confidence=0.70, max_steps=10)
    query = "Which release first introduced System 1 Strands Decider E2B and dropped latency to ~180ms?"
    res = pbs.search(query=query, items=items, labels=labels)
    return {
        "total_versions": len(items),
        "expected": f"v0.{target_ver}.0",
        "found": res.best_label,
        "matched": res.best_label == f"v0.{target_ver}.0",
        "confidence": round(res.confidence, 4),
        "steps": res.steps,
        "stopped_by_direct_hit": res.stopped_by_direct_hit,
        "latency_ms": round(res.total_latency_ms, 1),
        "trace": [
            {
                "step": s.step,
                "pivot": s.pivot_label,
                "probs": [round(x, 3) for x in s.probs],
                "max_p": round(s.max_posterior, 3),
                "direct_hit": s.direct_hit,
            }
            for s in res.trace
        ],
    }


def main() -> None:
    project_root = Path(__file__).resolve().parent.parent
    cfg = load_config(project_root)
    client = SystemOneHttpClient(
        endpoint=cfg.endpoint,
        model=cfg.model,
        api_key=cfg.api_key,
        timeout_sec=cfg.timeout_sec,
    )
    if not client.health_check():
        raise SystemExit(f"Endpoint unreachable: {cfg.endpoint}")

    print("=== Running Decontaminated 5-Method Retrieval Comparison ===")
    retrieval_agg = eval_retrieval_suite(client, project_root)
    for method, stats in retrieval_agg.items():
        print(
            f"{method:22s} | R@1={stats['recall_at_1']:.3f} {stats['recall_at_1_ci95']} "
            f"R@3={stats['recall_at_3']:.3f} | build={stats['build_ms']:.1f}ms "
            f"avg_search={stats['avg_search_ms']:.1f}ms | exp={stats['avg_expansions']} calls={stats['avg_api_calls']}"
        )

    print("\n=== Running Monotonic Release-History Binary Search ===")
    bbs_res = eval_monotonic_binary_search(client)
    print(json.dumps(bbs_res, ensure_ascii=False, indent=2))

    out_path = project_root / "experiments" / "benchmark_v2_results.json"
    out_path.write_text(
        json.dumps(
            {
                "decontaminated": True,
                "excluded_files": sorted(CONTAMINANT_FILES),
                "retrieval_comparison": retrieval_agg,
                "monotonic_binary_search": bbs_res,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"\nSaved to {out_path}")


if __name__ == "__main__":
    main()
