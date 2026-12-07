"""System 1 Pathfinder 公式 CLI (`sys1-find`)。

Subcommands:
    sys1-find tree    --root <dir> --query <text> [--provider ...] [--json]
    sys1-find bisect  --query <text> (--file <md> | --git-log --repo <dir>) [--json]
    sys1-find health  [--provider ...] [--json]
    sys1-find mcp     [--provider ...]
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from dataclasses import replace
from pathlib import Path
from typing import Sequence

from .binary_bayes import ProbabilisticBinarySearch
from .config import PathfinderConfig, ProviderName, load_config
from .mcp_server import load_git_commits, load_markdown_sections, run_stdio_server
from .providers import create_client
from .sprt import SPRTMonitor
from .tree_search import FileSystemTreeAdapter, Pathfinder


def _apply_cli_overrides(cfg: PathfinderConfig, args: argparse.Namespace) -> PathfinderConfig:
    """CLI 引数によるプロバイダ・モデル・エンドポイント・温度の上書きを反映する。"""
    updates: dict = {}
    cli_provider = getattr(args, "provider", None)
    if cli_provider and cli_provider != cfg.provider:
        prov: ProviderName = cli_provider
        default_ep = {
            "systemone": "http://127.0.0.1:8001",
            "gemini": "https://generativelanguage.googleapis.com/v1beta",
            "openai_compat": "https://api.openai.com/v1",
            "bedrock": "",
            "mock": "",
        }[prov]
        default_model = {
            "systemone": "strands-decider-e2b",
            "gemini": "gemini-3.5-flash-lite",
            "openai_compat": "gpt-4o-mini",
            "bedrock": "anthropic.claude-3-5-haiku-20241022-v1:0",
            "mock": "mock",
        }[prov]
        api_key = cfg.api_key
        if prov == "gemini" and os.getenv("GEMINI_API_KEY"):
            api_key = os.getenv("GEMINI_API_KEY", "").strip()
        elif prov == "openai_compat" and os.getenv("OPENAI_API_KEY"):
            api_key = os.getenv("OPENAI_API_KEY", "").strip()
        updates.update({"provider": prov, "endpoint": default_ep, "model": default_model, "api_key": api_key})

    if getattr(args, "endpoint", None):
        updates["endpoint"] = args.endpoint.rstrip("/")
    if getattr(args, "model", None):
        updates["model"] = args.model
    if getattr(args, "temperature", None) is not None:
        updates["temperature"] = float(args.temperature)
    return replace(cfg, **updates) if updates else cfg


def _add_common_provider_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--provider",
        choices=["systemone", "gemini", "openai_compat", "bedrock", "mock"],
        default=None,
        help="デシジョンモデルプロバイダ（未指定時は DECIDER_PROVIDER または systemone）",
    )
    parser.add_argument("--endpoint", type=str, default=None, help="接続先エンドポイント URL 上書き")
    parser.add_argument("--model", type=str, default=None, help="モデル名 / Model ID 上書き")
    parser.add_argument("--json", action="store_true", help="結果を JSON で標準出力へ返す")
    parser.add_argument("--verbose", action="store_true", help="詳細ログを stderr へ出力")


def build_parser() -> argparse.ArgumentParser:
    """CLI 引数パーサーを構築する。"""
    parser = argparse.ArgumentParser(
        prog="sys1-find",
        description="Zero-index RAG-less tree search, Bayesian binary search, and MCP server for System 1 decision models.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # 1. tree
    p_tree = sub.add_parser("tree", help="RAG レス階層木経路探索を実行")
    p_tree.add_argument("--root", type=Path, default=Path("."), help="探索ルートディレクトリ")
    p_tree.add_argument("--query", type=str, required=True, help="自然文探索クエリ")
    p_tree.add_argument("--top-k", type=int, default=1, help="取得するターゲット数")
    p_tree.add_argument("--temperature", type=float, default=None, help="温度スケーリング係数")
    p_tree.add_argument(
        "--scoring-mode",
        choices=["normalized", "noul_independent"],
        default="normalized",
        help="確率尺度モード",
    )
    p_tree.add_argument("--beam-width", type=int, default=None, help="ヒープ保持上限")
    p_tree.add_argument("--sprt", action="store_true", help="保守的 Beta 密度比 SPRT 早期打ち切りを有効化")
    _add_common_provider_args(p_tree)

    # 2. bisect
    p_bisect = sub.add_parser("bisect", help="順序履歴に対する自然言語ベイズ二分探索を実行")
    p_bisect.add_argument("--query", type=str, required=True, help="特定したい変化点・出来事")
    src_group = p_bisect.add_mutually_exclusive_group(required=True)
    src_group.add_argument("--file", type=Path, help="時系列 Markdown / テキストファイル")
    src_group.add_argument("--git-log", action="store_true", help="Git リポジトリのコミット履歴を探索")
    p_bisect.add_argument("--repo", type=Path, default=Path("."), help="--git-log 時のリポジトリパス")
    p_bisect.add_argument("--max-commits", type=int, default=50, help="--git-log 時の対象コミット数上限")
    p_bisect.add_argument("--max-steps", type=int, default=16, help="最大ステップ数")
    _add_common_provider_args(p_bisect)

    # 3. health
    p_health = sub.add_parser("health", help="プロバイダ設定と疎通を確認")
    _add_common_provider_args(p_health)

    # 4. mcp
    p_mcp = sub.add_parser("mcp", help="組み込み MCP (stdio) サーバーを起動")
    _add_common_provider_args(p_mcp)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """`sys1-find` CLI エントリーポイント。"""
    parser = build_parser()
    args = parser.parse_args(argv)

    logging.basicConfig(
        stream=sys.stderr,
        level=logging.DEBUG if args.verbose else logging.WARNING,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )

    cfg = _apply_cli_overrides(load_config(Path.cwd()), args)

    if args.command == "mcp":
        return run_stdio_server(cfg)

    client = create_client(cfg)

    if args.command == "health":
        ok = client.health_check() if hasattr(client, "health_check") else True
        payload = {
            "provider": cfg.provider,
            "endpoint": cfg.endpoint,
            "model": cfg.model,
            "healthy": bool(ok),
        }
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            status_str = "OK" if ok else "UNREACHABLE"
            print(f"[{status_str}] provider={cfg.provider} model={cfg.model} endpoint={cfg.endpoint}")
        return 0 if ok else 2

    if args.command == "tree":
        sprt = (
            SPRTMonitor(theta0=0.35, theta1=0.55, alpha=0.05, beta=0.10, mode="beta_density")
            if args.sprt
            else None
        )
        root = args.root.resolve()
        finder = Pathfinder(
            client=client,
            adapter=FileSystemTreeAdapter(root),
            temperature=cfg.temperature,
            prob_epsilon=cfg.prob_epsilon,
            stop_threshold=cfg.stop_threshold,
            max_expansions=cfg.max_expansions,
            max_depth=cfg.max_depth,
            scoring_mode=args.scoring_mode,
            beam_width=args.beam_width,
            sprt_monitor=sprt,
        )
        res = finder.search(query=args.query, root_id=str(root), top_k=args.top_k)
        out = {
            "query": res.query,
            "provider": cfg.provider,
            "expansions": res.expansions,
            "leaf_checks": res.leaf_checks,
            "api_calls": res.api_calls,
            "total_latency_ms": round(res.total_latency_ms, 1),
            "stopped_by_sprt": res.stopped_by_sprt,
            "targets": [
                {
                    "path": t.node.node_id,
                    "label": t.node.label,
                    "cumulative_cost": round(t.cumulative_cost, 4),
                    "sufficiency_prob": round(t.sufficiency_prob, 4),
                }
                for t in res.targets
            ],
        }
        if args.json:
            print(json.dumps(out, ensure_ascii=False, indent=2))
        else:
            print(
                f"Query: {res.query}\n"
                f"Stats: provider={cfg.provider}, expansions={res.expansions}, "
                f"leaf_checks={res.leaf_checks}, api_calls={res.api_calls}, "
                f"latency={res.total_latency_ms:.1f} ms, stopped_by_sprt={res.stopped_by_sprt}"
            )
            if not res.targets:
                print("Result: No target reached stop_threshold.")
            for i, t in enumerate(res.targets, 1):
                print(f"Target #{i}: {t.node.node_id} (cost={t.cumulative_cost:.3f}, suff={t.sufficiency_prob:.3f})")
        return 0

    if args.command == "bisect":
        if args.file is not None:
            items, labels = load_markdown_sections(args.file.resolve())
        else:
            items, labels = load_git_commits(args.repo.resolve(), max_commits=args.max_commits)
        if not items:
            print("No ordered entries found.", file=sys.stderr)
            return 1
        pbs = ProbabilisticBinarySearch(client=client, max_steps=args.max_steps)
        res = pbs.search(query=args.query, items=items, labels=labels)
        out = {
            "query": res.query,
            "provider": cfg.provider,
            "total_items": len(items),
            "best_index": res.best_index,
            "best_label": res.best_label,
            "confidence": round(res.confidence, 4),
            "steps": res.steps,
            "stopped_by_direct_hit": res.stopped_by_direct_hit,
            "total_latency_ms": round(res.total_latency_ms, 1),
        }
        if args.json:
            print(json.dumps(out, ensure_ascii=False, indent=2))
        else:
            print(
                f"Query: {res.query}\n"
                f"Best:  [{res.best_index + 1}/{len(items)}] {res.best_label} "
                f"(conf={res.confidence:.4f}, steps={res.steps}, direct_hit={res.stopped_by_direct_hit}, "
                f"latency={res.total_latency_ms:.1f} ms)"
            )
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
