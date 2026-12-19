"""System 1 Pathfinder 公式 CLI (`sys1-find` / `sys1-sort` / `sys1-triage` / `sys1-curate`)。

Subcommands:
    sys1-find tree    --root <dir> --query <text> [--provider ...] [--json]
    sys1-find bisect  --query <text> (--file <md> | --git-log --repo <dir>) [--json]
    sys1-find sort    --dir <dir> [--criterion <text> | --wizard] [--json]
    sys1-find triage  --inbox <dir> --target <dir> [--criterion <text>] [--apply] [--json]
    sys1-find undo    [--journal <path>] [--json]
    sys1-find curate  --dir <dir> [--policy <text>] [--out-manifest <path>] [--json]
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
from .capabilities import infer_model_capabilities
from .config import PathfinderConfig, ProviderName, load_config, load_stage3_config, load_stage3_options
from .criterion_elicitor import CriterionElicitor
from .decision_filing import DecisionFiler, FolderTreeAdapter
from .decision_sort import DecisionSorter
from .mcp_server import (
    DEFAULT_SORT_HYPOTHESES,
    load_git_commits,
    load_markdown_sections,
    resolve_triage_thresholds,
    run_stdio_server,
)
from .plan_tokens import PlanTokenError
from .prerag_curator import PreRAGCurator
from .providers import create_client, create_stage3_client
from .sprt import SPRTMonitor
from .tree_search import FileSystemTreeAdapter, Pathfinder
from .ux_ops import (
    apply_triage_moves_with_token,
    format_curation_plan_friendly,
    format_filing_plan_friendly,
    format_skipped_media_note,
    format_sort_plan_friendly,
    issue_triage_plan_token,
    load_directory_items_report,
    undo_last_transaction,
)


def _apply_cli_overrides(cfg: PathfinderConfig, args: argparse.Namespace) -> PathfinderConfig:
    """CLI 引数によるプロバイダ・モデル・エンドポイント・温度の上書きを反映する。"""
    updates: dict = {}
    cli_provider = getattr(args, "provider", None)
    if cli_provider and cli_provider != cfg.provider:
        prov: ProviderName = cli_provider
        default_ep = {
            "systemone": "http://127.0.0.1:8001",
            "gemini": "https://generativelanguage.googleapis.com/v1beta",
            "mock": "",
        }[prov]
        default_model = {
            "systemone": "strands-decider-e2b",
            "gemini": "gemini-decision-1",
            "mock": "mock",
        }[prov]
        api_key = cfg.api_key
        if prov == "gemini" and os.getenv("GEMINI_API_KEY"):
            api_key = os.getenv("GEMINI_API_KEY", "").strip()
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
        choices=["systemone", "gemini", "mock"],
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
        description="Zero-index search, content-based sort, Open-Set file triage, Pre-RAG curation, and MCP server for System 1 decision models.",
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
    p_tree.add_argument(
        "--sprt-leaf-only",
        action="store_true",
        default=None,
        help="SPRT を葉ノード観測のみに限定する（視覚探索時は --sprt と併用で自動有効）",
    )
    p_tree.add_argument(
        "--include-media",
        choices=["auto", "true", "false"],
        default="false",
        help="ネイティブ視覚探索（auto: マルチモーダル Decider 連動 / true: 強制 / false: テキストのみ）",
    )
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
    p_bisect.add_argument(
        "--mode",
        choices=["point", "transition"],
        default="point",
        help="point: 単一点イベント探索 / transition: 単調状態の初回変化点 (git bisect) 探索",
    )
    p_bisect.add_argument(
        "--reprobe-votes",
        type=int,
        default=1,
        help="transition モード時のピボット多数決反復回数（既定: 1）",
    )
    p_bisect.add_argument(
        "--symmetric-confirm",
        action="store_true",
        help="transition モード時の前後対称確認を有効化",
    )
    _add_common_provider_args(p_bisect)

    # 3. sort (Phase 7 親切 UX)
    p_sort = sub.add_parser("sort", help="タイトルや日付が曖昧な文書群を本文ベースで並び替え（デシジョンソート）")
    p_sort.add_argument("--dir", type=Path, required=True, help="並び替え対象ディレクトリ")
    p_sort.add_argument(
        "--criterion",
        type=str,
        default="Sort from earlier prerequisite/draft to later follow-up/revised/final version.",
        help="並び替え基準（自然言語）",
    )
    p_sort.add_argument(
        "--wizard",
        action="store_true",
        help="2 択具体例ウィザードで並び替え基準を対話的に特定してから実行",
    )
    p_sort.add_argument("--recursive", action="store_true", help="サブディレクトリも含める")
    p_sort.add_argument("--max-files", type=int, default=30, help="最大対象ファイル数")
    p_sort.add_argument(
        "--include-media",
        choices=["auto", "true", "false"],
        default="false",
        help="ネイティブ視覚ソート（auto: マルチモーダル Decider 連動 / true: 強制 / false: テキストのみ）",
    )
    _add_common_provider_args(p_sort)

    # 4. triage (Phase 7 親切 UX: デフォルト Dry-run & Undo 対応)
    p_triage = sub.add_parser("triage", help="既存フォルダへ Open-Set 自動仕訳（既定 Dry-run、--apply で安全移動）")
    p_triage.add_argument("--inbox", type=Path, required=True, help="未整理ファイルが入ったフォルダ")
    p_triage.add_argument("--target", type=Path, required=True, help="仕訳先の既存フォルダ階層ルート")
    p_triage.add_argument(
        "--criterion",
        type=str,
        default="Organize documents into the most appropriate existing folder by topic and department.",
        help="仕訳方針（自然言語）",
    )
    p_triage.add_argument("--apply", action="store_true", help="確認後に確信度の高い候補のみ実際に移動する（Undo ログ記録）")
    p_triage.add_argument("--journal", type=Path, default=Path(".sys1_undo_log.json"), help="Undo 復元ログの保存先")
    p_triage.add_argument("--max-files", type=int, default=30, help="最大処理ファイル数")
    p_triage.add_argument(
        "--include-media",
        choices=["auto", "true", "false"],
        default="false",
        help="ネイティブ視覚仕訳（auto: マルチモーダル Decider 連動 / true: 強制 / false: テキストのみ）",
    )
    p_triage.add_argument("--tau-accept", type=float, default=None, help="受理閾値上書き（未指定: 視覚 0.95 / テキスト 0.60）")
    p_triage.add_argument("--tau-reject", type=float, default=None, help="棄却閾値上書き（未指定: 視覚 0.05 / テキスト 0.40）")
    _add_common_provider_args(p_triage)

    # 5. undo (Phase 7 安心ロールバック)
    p_undo = sub.add_parser("undo", help="直前の `triage --apply` によるファイル移動を完全に元へ戻す")
    p_undo.add_argument("--journal", type=Path, default=Path(".sys1_undo_log.json"), help="Undo 復元ログのパス")
    p_undo.add_argument("--json", action="store_true", help="結果を JSON で標準出力へ返す")
    p_undo.add_argument("--verbose", action="store_true", help="詳細ログを stderr へ出力")

    # 6. curate (Phase 7 Pre-RAG お掃除)
    p_curate = sub.add_parser("curate", help="RAG DB 構築前に最新版厳選・旧版アーカイブ・ノイズ/機密除外を実行（非破壊）")
    p_curate.add_argument("--dir", type=Path, required=True, help="社内資料のルートフォルダ")
    p_curate.add_argument(
        "--policy",
        type=str,
        default=(
            "Accept official corporate policies, technical specs, guides, or operational rules. "
            "Reject personal memos, junk/blank templates, office chores, and strictly confidential records."
        ),
        help="RAG 登録可否ポリシー（自然言語）",
    )
    p_curate.add_argument("--recursive", action="store_true", help="サブディレクトリを再帰探索")
    p_curate.add_argument("--max-files", type=int, default=80, help="最大検査ファイル数")
    p_curate.add_argument("--out-manifest", type=Path, default=None, help="キュレーション結果 JSON の保存先")
    p_curate.add_argument(
        "--stage3-provider",
        choices=["systemone", "gemini", "mock"],
        default=None,
        help="Hybrid Pre-RAG: Stage 3（最新版判定）だけ上位モデルへ委譲するプロバイダ",
    )
    p_curate.add_argument("--stage3-endpoint", type=str, default=None, help="Stage 3 の接続先 URL 上書き")
    p_curate.add_argument("--stage3-model", type=str, default=None, help="Stage 3 のモデル名上書き")
    p_curate.add_argument(
        "--stage3-escalation",
        choices=["always", "uncertain_only"],
        default=None,
        help="Stage 3 のエスカレーション方式（既定: .env または always）",
    )
    p_curate.add_argument(
        "--stage3-symmetric",
        action="store_true",
        help="Stage 3 の対称評価（位置バイアス緩和）を有効化",
    )
    p_curate.add_argument(
        "--include-media",
        choices=["auto", "true", "false"],
        default="false",
        help="ネイティブ視覚 Pre-RAG（auto: マルチモーダル Decider 連動 / true: 強制 / false: テキストのみ）",
    )
    _add_common_provider_args(p_curate)

    # 7. health
    p_health = sub.add_parser("health", help="プロバイダ設定と疎通を確認")
    _add_common_provider_args(p_health)

    # 8. mcp
    p_mcp = sub.add_parser("mcp", help="組み込み MCP (stdio) サーバーを起動")
    _add_common_provider_args(p_mcp)

    return parser


def _force_utf8_console() -> None:
    """CLI 出力を UTF-8 に固定し、cp932 コンソールでの UnicodeEncodeError を防ぐ。

    `reconfigure` を持たないストリーム(リダイレクトされた io.StringIO 等)はスキップする。
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (ValueError, OSError):
            pass


def main(argv: Sequence[str] | None = None) -> int:
    """`sys1-find` CLI エントリーポイント。"""
    _force_utf8_console()
    parser = build_parser()
    args = parser.parse_args(argv)

    logging.basicConfig(
        stream=sys.stderr,
        level=logging.DEBUG if args.verbose else logging.WARNING,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )

    if args.command == "undo":
        res_undo = undo_last_transaction(args.journal.resolve())
        if args.json:
            print(json.dumps(res_undo, ensure_ascii=False, indent=2))
        else:
            print(res_undo["message"])
        return 0 if res_undo.get("ok") else 1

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
        caps = infer_model_capabilities(cfg.provider, cfg.model, cfg.endpoint)
        use_media = args.include_media == "true" or (
            args.include_media == "auto" and caps.is_multimodal
        )
        effective_sprt_leaf_only = (
            bool(args.sprt_leaf_only) if args.sprt_leaf_only is not None else bool(use_media)
        )
        sprt = (
            SPRTMonitor(theta0=0.35, theta1=0.55, alpha=0.05, beta=0.10, mode="beta_density")
            if args.sprt
            else None
        )
        root = args.root.resolve()
        adapter_t = FileSystemTreeAdapter(root, include_media=use_media)
        finder = Pathfinder(
            client=client,
            adapter=adapter_t,
            temperature=cfg.temperature,
            prob_epsilon=cfg.prob_epsilon,
            stop_threshold=cfg.stop_threshold,
            max_expansions=cfg.max_expansions,
            max_depth=cfg.max_depth,
            scoring_mode=args.scoring_mode,
            beam_width=args.beam_width,
            sprt_monitor=sprt,
            sprt_leaf_only=effective_sprt_leaf_only,
            sprt_min_observations=4,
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
            "sprt_leaf_only": effective_sprt_leaf_only,
            "include_media": args.include_media,
            "media_loaded": use_media,
            "skipped_low_resolution": list(getattr(adapter_t, "skipped_low_res", [])),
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
                f"latency={res.total_latency_ms:.1f} ms, stopped_by_sprt={res.stopped_by_sprt}, "
                f"media_loaded={use_media}"
            )
            if not res.targets:
                print("Result: No target reached stop_threshold.")
            for i, t in enumerate(res.targets, 1):
                print(f"Target #{i}: {t.node.node_id} (cost={t.cumulative_cost:.3f}, suff={t.sufficiency_prob:.3f})")
        return 0

    if args.command == "bisect":
        if args.file is not None:
            items_b, labels = load_markdown_sections(args.file.resolve())
        else:
            items_b, labels = load_git_commits(args.repo.resolve(), max_commits=args.max_commits)
        if not items_b:
            print("No ordered entries found.", file=sys.stderr)
            return 1
        pbs = ProbabilisticBinarySearch(
            client=client,
            max_steps=args.max_steps,
            mode=args.mode,
            reprobe_votes=args.reprobe_votes,
            symmetric_confirm=bool(args.symmetric_confirm),
        )
        b_res = pbs.search(query=args.query, items=items_b, labels=labels)
        out = {
            "query": b_res.query,
            "provider": cfg.provider,
            "total_items": len(items_b),
            "mode": args.mode,
            "reprobe_votes": args.reprobe_votes,
            "symmetric_confirm": bool(args.symmetric_confirm),
            "best_index": b_res.best_index,
            "best_label": b_res.best_label,
            "confidence": round(b_res.confidence, 4),
            "steps": b_res.steps,
            "stopped_by_direct_hit": b_res.stopped_by_direct_hit,
            "total_latency_ms": round(b_res.total_latency_ms, 1),
        }
        if args.json:
            print(json.dumps(out, ensure_ascii=False, indent=2))
        else:
            print(
                f"Query: {b_res.query}\n"
                f"Best:  [{b_res.best_index + 1}/{len(items_b)}] {b_res.best_label} "
                f"(conf={b_res.confidence:.4f}, steps={b_res.steps}, direct_hit={b_res.stopped_by_direct_hit}, "
                f"latency={b_res.total_latency_ms:.1f} ms)"
            )
        return 0

    if args.command == "sort":
        caps = infer_model_capabilities(cfg.provider, cfg.model, cfg.endpoint)
        items, media_report = load_directory_items_report(
            args.dir,
            recursive=args.recursive,
            max_files=args.max_files,
            include_media=args.include_media,
            capabilities=caps,
        )
        skipped_note = format_skipped_media_note(media_report["skipped_media"])
        if not items:
            print(f"並び替え可能なファイルが見つかりませんでした: {args.dir}", file=sys.stderr)
            if skipped_note:
                print(skipped_note, file=sys.stderr)
            return 1

        criterion = args.criterion
        anchors: tuple[tuple[str, bool], ...] = ()
        if args.wizard:
            print("🧭 2 択ウィザードを開始します（2〜3 問答えるだけで並び替え方針が決まります）。")

            def _cli_oracle(question: str) -> bool:
                while True:
                    ans = input(f"\n❓ {question}\n   [y = はい / n = いいえ] > ").strip().lower()
                    if ans in ("y", "yes", "1", "はい"):
                        return True
                    if ans in ("n", "no", "0", "いいえ"):
                        return False
                    print("   y または n で入力してください。")

            elicitor = CriterionElicitor(client=client, stop_confidence=0.80, max_api_calls=60)
            el_res = elicitor.elicit(
                hypotheses=DEFAULT_SORT_HYPOTHESES,
                items=items[:8],
                oracle_fn=_cli_oracle,
                max_questions=3,
            )
            criterion = el_res.identified_hypothesis.description
            anchors = tuple(el_res.anchor_examples[:2])
            print(f"\n✅ 特定された並び替え方針: {criterion}\n")

        sorter = DecisionSorter(client=client, max_api_calls=300, adaptive_stage2_ratio=3.0, seed=42)
        sort_plan = sorter.sort(items, criterion=criterion, anchor_examples=anchors)
        if args.json:
            payload_s = sort_plan.to_dict()
            payload_s["media_report"] = media_report
            print(json.dumps(payload_s, ensure_ascii=False, indent=2))
        else:
            print(format_sort_plan_friendly(sort_plan, items))
            if skipped_note:
                print(skipped_note)
        return 0

    if args.command == "triage":
        inbox = args.inbox.resolve()
        target = args.target.resolve()
        caps = infer_model_capabilities(cfg.provider, cfg.model, cfg.endpoint)
        items, media_report = load_directory_items_report(
            inbox,
            recursive=False,
            max_files=args.max_files,
            include_media=args.include_media,
            capabilities=caps,
        )
        skipped_note = format_skipped_media_note(media_report["skipped_media"])
        if not items:
            print(f"仕訳対象ファイルが見つかりませんでした: {inbox}", file=sys.stderr)
            if skipped_note:
                print(skipped_note, file=sys.stderr)
            return 1

        tau_accept, tau_reject, thr_mode = resolve_triage_thresholds(
            items,
            tau_accept=args.tau_accept,
            tau_reject=args.tau_reject,
        )
        adapter = FolderTreeAdapter.from_filesystem(target, view_mode="view_b_folder_summary")
        filer = DecisionFiler(
            client=client,
            adapter=adapter,
            top_m=3,
            tau_accept=tau_accept,
            tau_reject=tau_reject,
            max_api_calls=400,
        )
        filing_plan = filer.file_items(items, root_id=str(target), criterion=args.criterion)
        journal_path = args.journal.resolve()
        applied = None
        if args.apply:
            try:
                issued, ready_moves, _ambiguous_moves = issue_triage_plan_token(filing_plan)
                applied = apply_triage_moves_with_token(
                    ready_moves, issued.token, journal_path
                )
            except PlanTokenError as err:
                if args.json:
                    print(
                        json.dumps(
                            {
                                "ok": False,
                                "applied": False,
                                "error_code": err.code,
                                "error": err.message,
                                "ux_summary": (
                                    f"⚠️ 移動を実行できませんでした（{err.code}）。"
                                    "安全のため 1 件もファイルは移動していません。"
                                ),
                                "next_step_hint": "再プレビューしてから --apply をやり直してください。",
                            },
                            ensure_ascii=False,
                            indent=2,
                        )
                    )
                else:
                    print(
                        f"⚠️ 移動を実行できませんでした（{err.code}: {err.message}）。"
                        "1 件もファイルは移動していません。",
                        file=sys.stderr,
                    )
                return 1

        if args.json:
            payload = filing_plan.to_dict()
            payload["applied"] = bool(args.apply)
            payload["effective_thresholds"] = {
                "tau_accept": tau_accept,
                "tau_reject": tau_reject,
                "mode": thr_mode,
            }
            payload["media_report"] = media_report
            if applied:
                payload["plan_hash"] = applied.plan_hash
                payload["plan_id"] = applied.plan_id
                payload["transaction"] = {
                    "transaction_id": applied.transaction_id,
                    "moved_count": applied.moved_count,
                    "journal_path": applied.journal_path,
                    "plan_hash": applied.plan_hash,
                    "plan_id": applied.plan_id,
                }
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print(format_filing_plan_friendly(filing_plan, items, target_root=target, applied=applied))
            if skipped_note:
                print(skipped_note)
        return 0

    if args.command == "curate":
        caps = infer_model_capabilities(cfg.provider, cfg.model, cfg.endpoint)
        items, media_report = load_directory_items_report(
            args.dir,
            recursive=args.recursive,
            max_files=args.max_files,
            include_media=args.include_media,
            capabilities=caps,
        )
        skipped_note = format_skipped_media_note(media_report["skipped_media"])
        if not items:
            print(f"キュレーション対象文書が見つかりませんでした: {args.dir}", file=sys.stderr)
            if skipped_note:
                print(skipped_note, file=sys.stderr)
            return 1

        # Hybrid Pre-RAG (Issue #10): 引数 > .env の順で Stage 3 を解決する（os.environ は変更しない）
        stage3_escalation, stage3_symmetric = load_stage3_options()
        if args.stage3_escalation is not None:
            stage3_escalation = args.stage3_escalation
        if args.stage3_symmetric:
            stage3_symmetric = True
        stage3_cfg = load_stage3_config(
            provider_override=args.stage3_provider,
            endpoint_override=args.stage3_endpoint,
            model_override=args.stage3_model,
        )
        stage3_client = create_stage3_client(stage3_cfg)

        curator = PreRAGCurator(
            client=client,
            max_api_calls=300,
            seed=42,
            stage3_client=stage3_client,
            stage3_escalation_mode=stage3_escalation,
            stage3_symmetric_eval=stage3_symmetric,
        )
        curation_plan = curator.curate(items, policy=args.policy)
        payload = curation_plan.to_dict()
        payload["media_report"] = media_report
        if args.out_manifest is not None:
            out_path = args.out_manifest.resolve()
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print(format_curation_plan_friendly(curation_plan))
            if skipped_note:
                print(skipped_note)
            if args.out_manifest is not None:
                print(f"💾 マニフェストを保存しました: {args.out_manifest.resolve()}")
        return 0

    return 1


def main_sort(argv: Sequence[str] | None = None) -> int:
    """`sys1-sort` ショートカットエントリーポイント。"""
    args_list = list(sys.argv[1:] if argv is None else argv)
    return main(["sort", *args_list])


def main_triage(argv: Sequence[str] | None = None) -> int:
    """`sys1-triage` ショートカットエントリーポイント。"""
    args_list = list(sys.argv[1:] if argv is None else argv)
    return main(["triage", *args_list])


def main_curate(argv: Sequence[str] | None = None) -> int:
    """`sys1-curate` ショートカットエントリーポイント。"""
    args_list = list(sys.argv[1:] if argv is None else argv)
    return main(["curate", *args_list])


if __name__ == "__main__":
    sys.exit(main())
