"""RAG レス階層木経路探索 PoC の CLI 実行スクリプト。"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from systemone_pathfinder.client import DecisionClient, MockDecisionClient, SystemOneHttpClient
from systemone_pathfinder.config import load_config
from systemone_pathfinder.tree_search import FileSystemTreeAdapter, Pathfinder


def parse_args() -> argparse.Namespace:
    """コマンドライン引数を解析する。"""
    parser = argparse.ArgumentParser(description="System 1 Pathfinder PoC")
    parser.add_argument("--mode", choices=["mock", "live"], default="mock", help="実行モード")
    parser.add_argument("--root", type=Path, default=Path("."), help="探索ルートディレクトリ")
    parser.add_argument("--query", type=str, required=True, help="探索クエリ")
    parser.add_argument("--top-k", type=int, default=1, help="取得するターゲット数")
    parser.add_argument("--temperature", type=float, default=None, help="温度スケーリング係数")
    parser.add_argument(
        "--scoring-mode",
        choices=["normalized", "noul_independent"],
        default="normalized",
        help="確率尺度モード（normalized: 全階層和=1統一 / noul_independent: 全階層独立noul）",
    )
    parser.add_argument("--beam-width", type=int, default=None, help="ヒープ保持上限（省略時は無制限）")
    parser.add_argument("--verbose", action="store_true", help="詳細ログ出力")
    return parser.parse_args()


def main() -> int:
    """エントリーポイント。"""
    args = parse_args()
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )

    project_root = Path(__file__).resolve().parent.parent
    cfg = load_config(project_root)
    temp = args.temperature if args.temperature is not None else cfg.temperature

    client: DecisionClient
    if args.mode == "live":
        http_client = SystemOneHttpClient(
            endpoint=cfg.endpoint,
            model=cfg.model,
            api_key=cfg.api_key,
            timeout_sec=cfg.timeout_sec,
        )
        if not http_client.health_check():
            logging.error("Live endpoint %s is unreachable.", cfg.endpoint)
            return 2
        client = http_client
    else:
        client = MockDecisionClient()

    adapter = FileSystemTreeAdapter(args.root)
    finder = Pathfinder(
        client=client,
        adapter=adapter,
        temperature=temp,
        prob_epsilon=cfg.prob_epsilon,
        stop_threshold=cfg.stop_threshold,
        max_expansions=cfg.max_expansions,
        max_depth=cfg.max_depth,
        scoring_mode=args.scoring_mode,
        beam_width=args.beam_width,
    )

    result = finder.search(query=args.query, root_id=str(args.root.resolve()), top_k=args.top_k)

    print(f"Query: {result.query}")
    print(
        f"Stats: expansions={result.expansions}, leaf_checks={result.leaf_checks}, "
        f"api_calls={result.api_calls}, total_latency={result.total_latency_ms:.1f} ms, "
        f"stopped_by_sprt={result.stopped_by_sprt}"
    )
    if not result.targets:
        print("Result: No target reached stop_threshold.")
    else:
        for idx, t in enumerate(result.targets, 1):
            print(
                f"Target #{idx}: {t.node.node_id} "
                f"(cost={t.cumulative_cost:.3f}, suff={t.sufficiency_prob:.3f})"
            )

    if args.verbose:
        print("\n--- Trace ---")
        for step in result.trace:
            top_str = ", ".join(f"{lbl}:{p:.3f}(g={g:.2f})" for lbl, p, g in step.selected_top)
            print(f"Step {step.step}: {step.expanded_node_id} -> [{top_str}]")

    return 0


if __name__ == "__main__":
    sys.exit(main())
