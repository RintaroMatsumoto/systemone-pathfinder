"""全アルゴリズム（階層木探索・ベイズ二分探索・Beta SPRT・アキネーター）の実機ベンチマーク。"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from systemone_pathfinder.akinator import AkinatorSearcher, Hypothesis
from systemone_pathfinder.binary_bayes import ProbabilisticBinarySearch
from systemone_pathfinder.client import DecisionClient, SystemOneHttpClient
from systemone_pathfinder.config import load_config
from systemone_pathfinder.sprt import SPRTMonitor, SPRTStatus
from systemone_pathfinder.tree_search import FileSystemTreeAdapter, Pathfinder

BENCHMARK_EXCLUDE_FILES = {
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


def run_tree_temperature_experiment(client: DecisionClient, workspace: Path) -> List[Dict[str, Any]]:
    """実験1: 温度スケーリング T による探索挙動・レイテンシ比較。"""
    queries = [
        ("calibration drift and temperature scaling", "03_algorithm_catalog.md"),
        ("先行事例と空白地帯の調査", "02_market_and_gap_survey.md"),
        ("SystemOneHttpClient proxy bypass", "client.py"),
    ]
    adapter = FileSystemTreeAdapter(workspace, exclude_files=BENCHMARK_EXCLUDE_FILES)
    rows: List[Dict[str, Any]] = []

    for temp in (1.0, 1.5, 2.0):
        for query, expected_name in queries:
            finder = Pathfinder(
                client=client,
                adapter=adapter,
                temperature=temp,
                stop_threshold=0.70,
                max_expansions=15,
                scoring_mode="normalized",
            )
            res = finder.search(query=query, root_id=str(workspace.resolve()), top_k=1)
            hit_name = res.targets[0].node.label if res.targets else "NONE"
            rows.append(
                {
                    "temperature": temp,
                    "query": query,
                    "expected": expected_name,
                    "hit": hit_name,
                    "matched": hit_name == expected_name,
                    "expansions": res.expansions,
                    "api_calls": res.api_calls,
                    "latency_ms": round(res.total_latency_ms, 1),
                    "cost": round(res.targets[0].cumulative_cost, 3) if res.targets else None,
                }
            )
    return rows


def run_binary_bayes_experiment(client: DecisionClient, daily_log_path: Path) -> Dict[str, Any]:
    """実験2: 時系列日報データに対する Burnashev-Zigangirov 型ベイズ二分探索。"""
    text = daily_log_path.read_text(encoding="utf-8", errors="replace")
    sections = re.split(r"(?m)^(?=## )", text)
    date_sections = [s.strip() for s in sections if s.strip().startswith("## 20")]
    date_sections.reverse()
    labels = [s.splitlines()[0].lstrip("# ").strip()[:30] for s in date_sections]

    pbs = ProbabilisticBinarySearch(client=client, error_floor=0.08, stop_confidence=0.75, max_steps=10)
    query = "Strands Decider v2 E2B を M1 で稼働し GPU bf16 で 0.17〜0.47秒を計測した日"
    res = pbs.search(query=query, items=date_sections, labels=labels)
    return {
        "total_sections": len(date_sections),
        "query": query,
        "best_index": res.best_index,
        "best_label": res.best_label,
        "confidence": round(res.confidence, 4),
        "steps": res.steps,
        "stopped_by_direct_hit": res.stopped_by_direct_hit,
        "latency_ms": round(res.total_latency_ms, 1),
        "trace": [
            {
                "step": s.step,
                "pivot": s.pivot_label,
                "probs_b_h_a": [round(x, 3) for x in s.probs],
                "max_p": round(s.max_posterior, 3),
                "direct_hit": s.direct_hit,
            }
            for s in res.trace
        ],
    }


def run_sprt_experiment(client: DecisionClient, workspace: Path) -> List[Dict[str, Any]]:
    """実験3: Beta 密度比 SPRT による存在する情報 vs 存在しない情報の早期打ち切り検証。"""
    docs_dir = workspace / "docs"
    doc_files = sorted(p for p in docs_dir.glob("*.md") if p.name not in BENCHMARK_EXCLUDE_FILES)
    snippets = [p.read_text(encoding="utf-8", errors="replace")[:1200] for p in doc_files]

    cases = [
        ("存在するテーマ", "System 1 decision model calibrated probability -log(p) search"),
        ("存在しないテーマ", "量子テレポーテーションによる宇宙船ワープエンジンの設計レシピ"),
    ]
    results: List[Dict[str, Any]] = []
    for label, query in cases:
        monitor = SPRTMonitor(
            theta0=0.25,
            theta1=0.75,
            alpha=0.05,
            beta=0.10,
            mode="beta_density",
            concentration=4.0,
        )
        total_lat = 0.0
        final_status = SPRTStatus.CONTINUE
        for snip in snippets:
            resp = client.decide(
                state=f"Query: {query}\nDocument:\n{snip}",
                questions={"rel": {"type": "noul", "instructions": "Does this document contain info about the Query?"}},
            )
            total_lat += resp.latency_ms
            p = float(resp.answers["rel"].get("noul", 0.5))
            final_status = monitor.update(p)
            if final_status != SPRTStatus.CONTINUE:
                break
        results.append(
            {
                "case": label,
                "mode": monitor.mode,
                "steps_taken": len(monitor.history),
                "final_status": final_status.value,
                "cumulative_llr": round(monitor.cumulative_llr, 3),
                "wald_expected_h0_steps": round(monitor.wald_expected_steps("H0"), 2),
                "latency_ms": round(total_lat, 1),
                "probs": [round(s.observation, 3) for s in monitor.history],
            }
        )
    return results


def run_akinator_experiment(client: DecisionClient) -> Dict[str, Any]:
    """実験4: 情報利得最大化によるアキネーター型障害切り分け。"""
    hypotheses = [
        Hypothesis("H1_PROXY", "HTTP_PROXY env var intercepts local/Tailscale IP and causes 400 Bad Request"),
        Hypothesis("H2_VRAM_OOM", "Strata LLM and Strands Decider run simultaneously and exceed 12GB VRAM"),
        Hypothesis("H3_NOUL_KEY", "Client parses 'probability' key instead of 'noul' key in /v1/systemone response"),
        Hypothesis("H4_BATCH_DRIFT", "Choice batch splitting across >12 candidates distorts cross-batch probabilities"),
        Hypothesis("H5_CPU_SLOW", "Strands Decider runs on CPU instead of CUDA GPU causing 5-7s per call"),
    ]
    questions = [
        "Does the error happen before reaching the M1 server (e.g., HTTP 400 Direct IP not allowed)?",
        "Does the model execute successfully but return 0.0 or missing confidence for yes/no checks?",
        "Is latency abnormally slow (5 seconds or more per single call)?",
        "Does the issue only appear when a directory has more than 12 children?",
        "Are two GPU models loaded on M1 at the same time?",
    ]
    true_answers = {
        questions[0]: True,
        questions[1]: False,
        questions[2]: False,
        questions[3]: False,
        questions[4]: False,
    }
    searcher = AkinatorSearcher(client=client, stop_confidence=0.85)
    res = searcher.run(hypotheses, questions, oracle_fn=lambda q: true_answers[q], max_questions=5)
    return {
        "target": "H1_PROXY",
        "identified": res.identified_id,
        "confidence": round(res.confidence, 4),
        "converged": res.converged,
        "questions_asked": res.questions_asked,
        "matrix_build_latency_ms": round(res.total_latency_ms, 1),
        "trace": [
            {
                "step": s.step,
                "question": s.question,
                "ig_bits": round(s.expected_info_gain, 3),
                "answer_yes": s.answer_yes,
                "top": s.top_hypothesis_id,
                "top_p": round(s.top_posterior, 4),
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

    print("=== 1. Tree Search Temperature Experiment ===")
    tree_rows = run_tree_temperature_experiment(client, project_root)
    for r in tree_rows:
        print(r)

    print("\n=== 2. Probabilistic Binary Search Experiment ===")
    daily_log = Path(
        os.getenv("DAILY_LOG_PATH", str(project_root / "data" / "daily_log.md"))
    )
    if daily_log.is_file():
        bbs_res = run_binary_bayes_experiment(client, daily_log)
        print(json.dumps(bbs_res, ensure_ascii=False, indent=2))
    else:
        bbs_res = {"skipped": "Set DAILY_LOG_PATH to run on a local chronological log."}
        print(bbs_res)

    print("\n=== 3. Beta-Density SPRT Early Stopping Experiment ===")
    sprt_res = run_sprt_experiment(client, project_root)
    print(json.dumps(sprt_res, ensure_ascii=False, indent=2))

    print("\n=== 4. Akinator Info-Gain Experiment ===")
    aki_res = run_akinator_experiment(client)
    print(json.dumps(aki_res, ensure_ascii=False, indent=2))

    out_path = project_root / "experiments" / "benchmark_results.json"
    out_path.write_text(
        json.dumps(
            {
                "tree_temperature": tree_rows,
                "binary_bayes": bbs_res,
                "sprt": sprt_res,
                "akinator": aki_res,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"\nSaved to {out_path}")


if __name__ == "__main__":
    main()
