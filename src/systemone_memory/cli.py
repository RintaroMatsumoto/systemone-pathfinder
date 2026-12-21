# -*- coding: utf-8 -*-
"""`sys1-memory` CLI: 記憶のキュレーション・マニフェスト確認・Undo。

使い方:
    sys1-memory curate --dir ./memory --out-manifest ./manifest.json
    sys1-memory calibrate --manifest ./manifest.json --template-out ./review_labels.json
    sys1-memory calibrate --manifest ./manifest.json --labels ./review_labels.json --out ./calibration.json [--apply]
    sys1-memory curate --dir ./memory --calibration ./calibration.json --store ./memory_store [--apply] --json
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

from .calibrate import calibrate_memory_gate, extract_review_template
from .conditional import (
    CALIBRATION_SCOPES,
    CLUSTER_LINKAGES,
    CURATION_POLICY_MODES,
    DEFAULT_CURATION_POLICY_MODE,
    DEFAULT_MAX_ARCHIVE_RISK,
    DEFAULT_POLICY_V010,
    DEFAULT_POLICY_V090,
    ESCALATION_MODES,
    STAGE2_BATCH_POLICIES,
    client_model_name,
)
from .escalation import create_escalator_from_env, read_strict_privacy_env
from .curate import (
    DEFAULT_POLICY,
    INCLUDE_MEDIA_MODES,
    TEMPORAL_MODES,
    curate_memory,
    format_memory_curation_ux,
)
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
    escalator = None
    if args.escalation_mode != "none":
        escalator = create_escalator_from_env()
    strict_privacy = bool(args.strict_privacy) or read_strict_privacy_env()
    res = curate_memory(
        _client(),
        entries,
        policy=args.policy,
        stage3_temporal_mode=args.temporal_mode,
        temporal_prior_weight=args.temporal_prior_weight,
        include_media=args.include_media,
        capabilities=caps,
        curation_policy_mode=args.policy_mode,
        conformal_alpha=args.conformal_alpha,
        calibration_path=str(args.calibration) if args.calibration else None,
        cluster_linkage=args.cluster_linkage,
        relation_probe_symmetric=not args.no_relation_symmetric,
        max_archive_risk=args.max_archive_risk,
        escalation_mode=args.escalation_mode,
        stage3_escalator=escalator,
        strict_privacy=strict_privacy,
        stage2_batch_policy=args.stage2_batch_policy,
        alpha_split_s1=args.alpha_s1,
        alpha_split_s2=args.alpha_s2,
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
        print(format_memory_curation_ux(res.manifest.decisions, res.stats))
        s = payload["stats"]
        print(f"対象 {s['total_input']} 件・クラスタ {s['cluster_count']} / Stage 2 呼出: {s['stage2_api_calls']} / 関係判定呼出: {s.get('relation_probe_api_calls', 0)}")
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
    from .curate import curation_category_counts

    categories = curation_category_counts(data.get("decisions", []))
    summary = {
        "revision": data.get("revision"),
        "actions": counts,
        "ux_categories": categories,
        "total": sum(counts.values()),
    }
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print(
            f"📋 マニフェスト要約（revision={summary['revision']} / 合計 {summary['total']} 件）: "
            f"最新版採用 {categories['latest_keep']} / 旧版アーカイブ {categories['archived']} / "
            f"条件違い併存 {categories['conditional_keep']} / 安全側保留 {categories['hold_review']}"
        )
    return 0


def _undo(args: argparse.Namespace) -> int:
    store = FileMemoryStore(args.store)
    res = store.undo_last_apply()
    print(json.dumps(res, ensure_ascii=False))
    return 0 if res.get("restored", 0) > 0 else 1


def _calibrate(args: argparse.Namespace) -> int:
    if args.template_out is not None:
        if args.manifest is None:
            print("error: --template-out には --manifest の指定が必要です。", file=sys.stderr)
            return 2
        payload = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
        tpl = extract_review_template(payload)
        args.template_out.parent.mkdir(parents=True, exist_ok=True)
        args.template_out.write_text(json.dumps(tpl, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if args.json:
            print(json.dumps(tpl, ensure_ascii=False, indent=2))
        else:
            print(
                f"📝 確認用ラベル記入シートを {args.template_out} へ出力しました（候補 {len(tpl['records'])} 件 / "
                f"校正に最低 {tpl['n_min_required']} 件必要）。"
            )
            print("各レコードの still_valid に true（残すべき）または false（古い版）を記入してから --labels / --records で校正してください。")
        return 0

    decider_model = ""
    try:
        decider_model = client_model_name(_client())
    except Exception:  # noqa: BLE001
        decider_model = ""

    result = calibrate_memory_gate(
        manifest_path=args.manifest,
        labels_path=args.labels,
        records_path=args.records,
        alpha=args.alpha,
        max_archive_risk=args.max_archive_risk,
        decider_model=decider_model,
        out_path=args.out,
        apply=bool(args.apply),
        calibration_scope=args.scope,
        alpha_s1=args.alpha_s1,
        alpha_s2=args.alpha_s2,
        split_seed=args.split_seed,
        channel="cli",
    )
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(result["ux_summary"])
        print(f"次の一手: {result['next_step_hint']}")
    return 0 if result.get("calibrated") else 1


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
    p_curate.add_argument(
        "--policy-mode",
        choices=list(CURATION_POLICY_MODES),
        default=DEFAULT_CURATION_POLICY_MODE,
        help="conditional_v010（既定・Stage 2 純化）、conditional_v090 / legacy_v080（研究・回帰用）",
    )
    p_curate.add_argument("--conformal-alpha", type=float, default=0.05, help="誤アーカイブ率の目標上限 α（既定 0.05）")
    p_curate.add_argument("--calibration", type=Path, default=None, help="校正 JSON のパス（省略時は L0：自動アーカイブなし）")
    p_curate.add_argument(
        "--cluster-linkage",
        choices=list(CLUSTER_LINKAGES),
        default="complete",
        help="候補クラスタリング（既定 complete：完全連結＋アンカーガード）",
    )
    p_curate.add_argument("--no-relation-symmetric", action="store_true", help="関係 probe の双方向平均化を無効化（研究用）")
    p_curate.add_argument(
        "--escalation-mode",
        choices=list(ESCALATION_MODES),
        default="none",
        help="S2 エスカレーション（既定 none。keep_only / full_archive_calibrated / full_archive_alpha_split）",
    )
    p_curate.add_argument("--strict-privacy", action="store_true", help="非ローカル S2 へのエスカレーションを全面遮断し fail-closed 保留にする")
    p_curate.add_argument(
        "--stage2-batch-policy",
        choices=list(STAGE2_BATCH_POLICIES),
        default=None,
        help="Stage 2 バッチ方針（v010 既定 topic_disjoint。single_document は研究用）",
    )
    p_curate.add_argument("--alpha-s1", type=float, default=None, help="full_archive_alpha_split の S1 分岐 α（既定 alpha/2）")
    p_curate.add_argument("--alpha-s2", type=float, default=None, help="full_archive_alpha_split の S2 分岐 α（既定 alpha - alpha_s1）")
    p_curate.add_argument(
        "--max-archive-risk",
        type=float,
        default=DEFAULT_MAX_ARCHIVE_RISK,
        help="実効アーカイブ閾値の上限安全床 min(lambda, max_archive_risk)（既定 0.50＝置換確率 50%% 未満を自動アーカイブ禁止）",
    )
    p_curate.add_argument("--json", action="store_true")
    p_curate.set_defaults(func=_curate)

    p_cal = sub.add_parser(
        "calibrate",
        help="確認済みラベルから条件付き記憶キュレーション用の校正 JSON を作成する（既定 dry-run）",
    )
    p_cal.add_argument("--manifest", type=Path, default=None, help="curate --out-manifest で保存したマニフェスト JSON")
    p_cal.add_argument("--labels", type=Path, default=None, help="確認済みラベル JSON/JSONL（[{id, still_valid}]）")
    p_cal.add_argument("--records", type=Path, default=None, help="スコア付き校正レコード JSON/JSONL（[{id, risk_score, still_valid}]）")
    p_cal.add_argument("--template-out", type=Path, default=None, help="マニフェストから未記入の確認シート JSON を書き出す先")
    p_cal.add_argument("--out", type=Path, default=None, help="校正 JSON の保存先（--apply 時のみ書込）")
    p_cal.add_argument("--alpha", type=float, default=0.05, help="誤アーカイブ率の目標上限 α（既定 0.05）")
    p_cal.add_argument(
        "--max-archive-risk",
        type=float,
        default=DEFAULT_MAX_ARCHIVE_RISK,
        help="安全床の上限リスク（既定 0.50）",
    )
    p_cal.add_argument("--apply", action="store_true", help="--out へ校正 JSON を書き出す（既定はプレビューのみ）")
    p_cal.add_argument(
        "--scope",
        choices=list(CALIBRATION_SCOPES),
        default=None,
        help="校正スコープ（省略時 manifest から自動判定: s1_single / hybrid_e2e_single / hybrid_alpha_split）",
    )
    p_cal.add_argument("--alpha-s1", type=float, default=None, help="hybrid_alpha_split の S1 分岐 α（既定 alpha/2）")
    p_cal.add_argument("--alpha-s2", type=float, default=None, help="hybrid_alpha_split の S2 分岐 α（既定 alpha - alpha_s1）")
    p_cal.add_argument("--split-seed", type=int, default=0, help="hybrid_alpha_split の Cal_1/Cal_2 分割シード（既定 0）")
    p_cal.add_argument("--json", action="store_true")
    p_cal.set_defaults(func=_calibrate)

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
        mode = getattr(args, "policy_mode", DEFAULT_CURATION_POLICY_MODE)
        if mode == "legacy_v080":
            args.policy = DEFAULT_POLICY
        elif mode == "conditional_v010":
            args.policy = DEFAULT_POLICY_V010
        else:
            args.policy = DEFAULT_POLICY_V090
    return args.func(args)


def _run_mcp() -> int:
    from .mcp_server import run_stdio_server

    return run_stdio_server()


if __name__ == "__main__":
    raise SystemExit(main())
