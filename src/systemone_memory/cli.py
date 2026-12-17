# -*- coding: utf-8 -*-
"""`sys1-memory` CLI: 記憶のキュレーション・マニフェスト確認・Undo。

使い方:
    sys1-memory curate --dir ./memory --out-manifest ./manifest.json
    sys1-memory curate --dir ./memory --store ./memory_store [--apply] --json
    sys1-memory manifest --path ./manifest.json
    sys1-memory undo --store ./memory_store
    sys1-memory purge --store ./memory_store --entry-id <id> [--dry-run|--apply] [--json]
    sys1-memory mcp
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, Optional, Sequence

from .curate import INCLUDE_MEDIA_MODES, TEMPORAL_MODES, curate_memory
from .loaders import load_directory_entries
from .store import FileMemoryStore, purge


def _force_utf8() -> None:
    for stream in (sys.stdout, sys.stderr):
        rec = getattr(stream, "reconfigure", None)
        if rec is not None:
            try:
                rec(encoding="utf-8", errors="replace")
            except (ValueError, OSError):
                pass


def _client():
    from systemone_pathfinder.config import load_config
    from systemone_pathfinder.providers import create_client

    return create_client(load_config(Path.cwd()))


def _capabilities():
    """現在の設定からデシジョンモデル能力プロファイルを推論する（失敗時は None）。"""
    try:
        from systemone_pathfinder.capabilities import infer_model_capabilities
        from systemone_pathfinder.config import load_config

        cfg = load_config(Path.cwd())
        return infer_model_capabilities(cfg.provider, cfg.model, cfg.endpoint)
    except Exception:  # noqa: BLE001
        return None


def _curate(args: argparse.Namespace) -> int:
    caps = _capabilities()
    categories: Dict[str, int] = {}
    entries = load_directory_entries(
        args.dir,
        recursive=not args.no_recursive,
        max_files=args.max_files,
        include_media=args.include_media,
        capabilities=caps,
        report=categories,
    )
    if not entries:
        print(f"記憶の対象ファイルが見つかりませんでした: {args.dir}", file=sys.stderr)
        return 1
    res = curate_memory(
        _client(),
        entries,
        policy=args.policy,
        stage3_temporal_mode=args.temporal_mode,
        temporal_prior_weight=args.temporal_prior_weight,
        include_media=args.include_media,
        capabilities=caps,
    )
    res.stats.update(
        {
            "loader_media_loaded": categories.get("media_loaded", 0),
            "loader_skipped_media": categories.get("skipped_media", 0),
            "loader_skipped_low_resolution": categories.get("skipped_low_resolution", 0),
        }
    )
    payload: Dict[str, Any] = {
        "dry_run": True if (args.store is None or not args.apply) else False,
        "stats": res.stats,
        "manifest": res.manifest.to_dict(),
        "reasons": res.reasons,
        "implicit_contradiction_candidates": [list(p) for p in res.implicit_contradiction_candidates],
    }
    if args.store is not None:
        if args.apply:
            store = FileMemoryStore(args.store)
            existing = {e.id for e in store.list_entries(include_inactive=True)}
            for e in entries:
                if e.id not in existing:
                    store.put(e)
            res.manifest.revision = int(
                json.loads((args.store / "manifest.json").read_text(encoding="utf-8"))["revision"]
            )
            payload["applied"] = store.apply(res.manifest)
        else:
            payload["would_apply_to_store"] = args.store.name
            payload["note"] = "プレビューのみです。ストアへ適用するには --apply を付けて再実行してください。"
    if args.out_manifest is not None:
        args.out_manifest.parent.mkdir(parents=True, exist_ok=True)
        args.out_manifest.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        s = payload["stats"]
        print(
            f"記憶 {s['total_input']} 件 → 採用 {s['kept']} 件"
            f"（アーカイブ {s['archived']} / 除外 {s['excluded']}・クラスタ {s['cluster_count']}）"
        )
        print(f"Stage 2 呼出: {s['stage2_api_calls']} / Stage 3 ローカル: {s['stage3_local_api_calls']}")
        if args.store is not None and not args.apply:
            print("※ プレビューのみ（ストア未変更）。適用するには --apply を付けて再実行してください。")
        elif args.store is not None and args.apply:
            print(f"✅ ストア {args.store} へ適用しました（sys1-memory undo --store {args.store} で復元可能）。")
        if args.out_manifest is not None:
            print(f"マニフェスト: {args.out_manifest.resolve()}")
    return 0


def _manifest(args: argparse.Namespace) -> int:
    raw = json.loads(Path(args.path).read_text(encoding="utf-8"))
    data = raw.get("manifest", raw)
    counts: Dict[str, int] = {}
    for d in data.get("decisions", []):
        counts[d["action"]] = counts.get(d["action"], 0) + 1
    summary = {"revision": data.get("revision"), "actions": counts, "total": sum(counts.values())}
    print(json.dumps(summary, ensure_ascii=False, indent=2) if args.json else summary)
    return 0


def _undo(args: argparse.Namespace) -> int:
    store = FileMemoryStore(args.store)
    res = store.undo_last_apply()
    print(json.dumps(res, ensure_ascii=False))
    return 0 if res.get("restored", 0) > 0 else 1


def _purge(args: argparse.Namespace) -> int:
    store = FileMemoryStore(args.store)
    res = purge(store, args.entry_id, dry_run=not bool(args.apply))
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        mode = "DRY-RUN (no files changed)" if res.get("dry_run") else "APPLIED (irreversible)"
        print(f"purge {args.entry_id}: {mode}")
        print(
            f"target={res.get('would_delete', 0)} deleted={res.get('deleted', 0)} "
            f"descendants={len(res.get('descendant_ids', []))} "
            f"remaining_descendants={res.get('remaining_descendants', 0)}"
        )
        if res.get("descendant_ids"):
            print("descendants: " + ", ".join(res["descendant_ids"]))
        print(res.get("warning", ""))
    if not res.get("found"):
        return 1
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    """CLI エントリーポイント。"""
    _force_utf8()
    parser = argparse.ArgumentParser(prog="sys1-memory", description="エージェント記憶の睡眠型キュレーション")
    sub = parser.add_subparsers(dest="command", required=True)

    p_curate = sub.add_parser("curate", help="記憶ディレクトリを整理してマニフェストを作る")
    p_curate.add_argument("--dir", type=Path, required=True)
    p_curate.add_argument("--policy", type=str, default=None)
    p_curate.add_argument("--no-recursive", action="store_true")
    p_curate.add_argument("--max-files", type=int, default=200)
    p_curate.add_argument("--out-manifest", type=Path, default=None)
    p_curate.add_argument("--store", type=Path, default=None, help="マニフェストを適用する記憶ストア（--apply 時のみ書込）")
    p_curate.add_argument("--apply", action="store_true", help="--store 指定時に実際にストアへ適用する（既定はプレビューのみ）")
    p_curate.add_argument("--temporal-mode", choices=list(TEMPORAL_MODES), default="prompt", help="Stage 3 の時間メタデータ連携方式")
    p_curate.add_argument("--temporal-prior-weight", type=float, default=1.0, help="prompt_prior 時のログオッズ時間事前重み")
    p_curate.add_argument(
        "--include-media",
        choices=list(INCLUDE_MEDIA_MODES),
        default="false",
        help="メディア添付モード（auto は multimodal Decider 連動、true は強制、false は無効）",
    )
    p_curate.add_argument("--json", action="store_true")
    p_curate.set_defaults(func=_curate)

    p_manifest = sub.add_parser("manifest", help="マニフェスト JSON を集計する")
    p_manifest.add_argument("--path", type=Path, required=True)
    p_manifest.add_argument("--json", action="store_true")
    p_manifest.set_defaults(func=_manifest)

    p_undo = sub.add_parser("undo", help="直近のマニフェスト適用を巻き戻す")
    p_undo.add_argument("--store", type=Path, required=True)
    p_undo.set_defaults(func=_undo)

    p_purge = sub.add_parser("purge", help="derived_from DAG ごと物理削除する（dry-run 既定）")
    p_purge.add_argument("--store", type=Path, required=True)
    p_purge.add_argument("--entry-id", type=str, required=True)
    mode_group = p_purge.add_mutually_exclusive_group()
    mode_group.add_argument("--dry-run", action="store_true", help="削除計画のみ表示（既定）")
    mode_group.add_argument("--apply", action="store_true", help="物理削除を実行（復元不能）")
    p_purge.add_argument("--json", action="store_true")
    p_purge.set_defaults(func=_purge)

    p_mcp = sub.add_parser("mcp", help="MCP stdio サーバーを起動（4 ツール）")
    p_mcp.set_defaults(func=lambda a: _run_mcp())

    args = parser.parse_args(argv)
    if hasattr(args, "policy") and args.policy is None:
        from .curate import DEFAULT_POLICY

        args.policy = DEFAULT_POLICY
    return args.func(args)


def _run_mcp() -> int:
    from .mcp_server import run_stdio_server

    return run_stdio_server()


if __name__ == "__main__":
    raise SystemExit(main())
