"""OpenCode 本番 RAG (E5-small + FTS5 + RRF) vs System 1 経路探索の直接比較ベンチマーク。"""

from __future__ import annotations

import json
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from systemone_pathfinder.client import SystemOneHttpClient
from systemone_pathfinder.config import load_config
from systemone_pathfinder.memory_adapter import MemoryTreeAdapter
from systemone_pathfinder.stats import clopper_pearson_ci, mcnemar_exact_test, wilcoxon_signed_rank_test
from systemone_pathfinder.tree_search import Pathfinder


def query_opencode_rag(query: str, limit: int = 3) -> Dict[str, Any]:
    """稼働中の会話記憶サービス (127.0.0.1:4577) へ検索リクエストを送る。"""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    payload = json.dumps({"query": query, "limit": limit}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        "http://127.0.0.1:4577/search",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    t0 = time.perf_counter()
    with opener.open(req, timeout=10.0) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    latency_ms = (time.perf_counter() - t0) * 1000.0
    hits = [r["session_id"] for r in data.get("results", [])]
    return {"hits": hits, "latency_ms": latency_ms}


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
        raise SystemExit(f"System 1 endpoint unreachable: {cfg.endpoint}")

    import os
    db_path = Path(os.getenv("OPENCODE_MEMORY_DB", "./memory.db"))
    if not db_path.is_file():
        raise SystemExit(f"Set OPENCODE_MEMORY_DB to a valid SQLite memory.db path (not found: {db_path})")
    # max_sessions_per_dir=None により古いセッション切り捨て交絡を排除
    adapter = MemoryTreeAdapter(db_path=db_path, max_sessions_per_dir=None)

    # Set OPENCODE_CASES_JSON to a JSON file containing [["query", "expected_session_id"], ...]
    cases_path = Path(os.getenv("OPENCODE_CASES_JSON", "./opencode_cases.json"))
    if not cases_path.is_file():
        raise SystemExit(f"Set OPENCODE_CASES_JSON to a valid query-target JSON file (not found: {cases_path})")
    cases = [tuple(item) for item in json.loads(cases_path.read_text(encoding="utf-8"))]

    finder = Pathfinder(
        client=client,
        adapter=adapter,
        temperature=1.0,
        stop_threshold=0.70,
        max_expansions=12,
        max_depth=3,
        scoring_mode="normalized",
    )

    rag_rows: List[Dict[str, Any]] = []
    sys1_rows: List[Dict[str, Any]] = []

    try:
        for query, expected_sid in cases:
            rag_res = query_opencode_rag(query, limit=3)
            rag_hits = rag_res["hits"]
            rag_rows.append(
                {
                    "query": query,
                    "expected": expected_sid,
                    "top1": rag_hits[0] if rag_hits else "NONE",
                    "r_at_1": bool(rag_hits and rag_hits[0] == expected_sid),
                    "r_at_3": expected_sid in rag_hits,
                    "latency_ms": round(rag_res["latency_ms"], 1),
                }
            )

            s1_res = finder.search(query, root_id=adapter.ROOT_ID, top_k=3)
            s1_hits = [t.node.label for t in s1_res.targets]
            sys1_rows.append(
                {
                    "query": query,
                    "expected": expected_sid,
                    "top1": s1_hits[0] if s1_hits else "NONE",
                    "r_at_1": bool(s1_hits and s1_hits[0] == expected_sid),
                    "r_at_3": expected_sid in s1_hits,
                    "latency_ms": round(s1_res.total_latency_ms, 1),
                    "expansions": s1_res.expansions,
                    "leaf_checks": s1_res.leaf_checks,
                    "api_calls": s1_res.api_calls,
                }
            )
    finally:
        adapter.close()

    def _summarize(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
        n = len(rows)
        k1 = sum(1 for r in rows if r["r_at_1"])
        k3 = sum(1 for r in rows if r["r_at_3"])
        ci1 = clopper_pearson_ci(k1, n)
        ci3 = clopper_pearson_ci(k3, n)
        return {
            "recall_at_1": round(k1 / n, 3),
            "recall_at_1_ci95": [round(ci1[0], 3), round(ci1[1], 3)],
            "recall_at_3": round(k3 / n, 3),
            "recall_at_3_ci95": [round(ci3[0], 3), round(ci3[1], 3)],
            "avg_latency_ms": round(sum(r["latency_ms"] for r in rows) / n, 1),
            "details": rows,
        }

    rag_sum = _summarize(rag_rows)
    s1_sum = _summarize(sys1_rows)
    stat_tests = {
        "mcnemar_r1": mcnemar_exact_test([r["r_at_1"] for r in rag_rows], [r["r_at_1"] for r in sys1_rows]),
        "mcnemar_r3": mcnemar_exact_test([r["r_at_3"] for r in rag_rows], [r["r_at_3"] for r in sys1_rows]),
        "wilcoxon_latency": wilcoxon_signed_rank_test(
            [r["latency_ms"] for r in rag_rows],
            [r["latency_ms"] for r in sys1_rows],
        ),
    }

    out_path = project_root / "experiments" / "benchmark_opencode_rag_vs_sys1.json"
    out_path.write_text(
        json.dumps(
            {
                "opencode_rag": rag_sum,
                "system1_pathfinder": s1_sum,
                "statistical_tests": stat_tests,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"Saved to {out_path}")


if __name__ == "__main__":
    main()
