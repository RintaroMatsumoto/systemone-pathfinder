"""統合 CLI エントリポイント ``sys1``（v0.10.1）。

単一コマンド ``sys1`` から全機能へ直感的にアクセスできる:
- ``sys1 doctor`` / ``sys1 capabilities``: 4 象限・能力・安全契約の診断
- ``sys1 mcp``: 全ドメイン統合 21 ツール MCP stdio サーバー起動
- ``sys1 find`` / ``sort`` / ``triage`` / ``curate`` / ``undo`` / ``memory`` / ``gate``:
  既存の 6 コマンド（``sys1-find`` / ``sys1-sort`` / ``sys1-triage`` / ``sys1-curate`` /
  ``sys1-memory`` / ``sys1-gate``）への統一エイリアス（後方互換 100% 維持）
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import replace
from typing import Optional, Sequence

from .capabilities import build_capability_report, parse_modalities_csv
from .config import PathfinderConfig, load_config, load_stage3_config
from .providers import create_client, create_stage3_client
from .unified_mcp import parse_profiles, run_unified_stdio_server


def _force_utf8_console() -> None:
    for stream in (sys.stdout, sys.stderr):
        rec = getattr(stream, "reconfigure", None)
        if rec is not None:
            try:
                rec(encoding="utf-8", errors="replace")
            except (ValueError, OSError):
                pass


def _resolve_cfg(args: argparse.Namespace) -> PathfinderConfig:
    cfg = load_config()
    if getattr(args, "provider", None):
        prov = args.provider
        cfg = replace(cfg, provider=prov)
        if prov == "mock" and not getattr(args, "model", None):
            cfg = replace(cfg, model="mock", endpoint="")
    if getattr(args, "endpoint", None):
        cfg = replace(cfg, endpoint=str(args.endpoint).rstrip("/"))
    if getattr(args, "model", None):
        cfg = replace(cfg, model=str(args.model))
    return cfg


def _format_doctor_text(report: dict) -> str:
    dec = report["decider"]
    env = report["environment"]
    rt = report["routing"]
    lines = [
        "=== System 1 Capability & Quadrant Doctor ===",
        f"Decider          : {dec['provider']} / {dec['model']} (local_only={dec['local_only']})",
        f"Decider Modality : {', '.join(dec['modalities'])} (multimodal={dec['is_multimodal']})",
        f"Caller Modality  : {', '.join(env['caller_modalities'])}",
        f"Local OCR Engine : {env['local_ocr_engine'] or 'not installed'}",
        f"Internal Sys2 VLM: {'configured' if env['internal_system2_configured'] else 'not configured'}",
        f"Active Quadrant  : {rt['quadrant']}",
        f"Recommended Gate : escalation_mode={rt['recommended_gate_escalation_mode']} (strict_privacy_ready={rt['strict_privacy_ready']})",
    ]
    if dec.get("healthy") is not None:
        lines.append(f"Endpoint Health  : {'OK' if dec['healthy'] else 'UNREACHABLE'}")
    if env.get("local_network_hint"):
        lines.append(f"Local LAN Hint   : {env['local_network_hint']}")
    vs = report.get("visual_search") or {}
    if vs:
        lines.append(
            f"Native Vision v{vs.get('version', '0.9.0')}: "
            f"{'YES (PNG/PDF >= ' + str(vs.get('image_min_long_edge_px', 512)) + 'px)' if vs.get('decider_native_vision') else 'NO (text-only fallback: skipped_media + local OCR / parent VLM required)'}"
        )
        tools = vs.get("tools") or {}
        if tools:
            lines.append("Visual Tools     : " + ", ".join(f"{k}={v}" for k, v in tools.items()))
    mh = report.get("memory_hygiene") or {}
    if mh:
        providers = "|".join(mh.get("escalation_providers") or [])
        lines.append(
            f"Memory Hygiene v{mh.get('version', '0.10.0')}: "
            f"policy={mh.get('default_policy_mode', 'conditional_v010')} "
            f"safety_floor={mh.get('default_max_archive_risk', 0.50)} "
            f"calibrate={mh.get('memory_calibrate', True)} "
            f"escalation_modes={'|'.join(mh.get('escalation_modes') or [])} "
            f"escalation_providers={providers} "
            f"default_escalation={mh.get('default_escalation_mode', 'none')} "
            f"s2_privacy=fail_closed "
            f"confirm_calibrate={mh.get('calibration_schema_version', '2')} "
            f"multimodal_memory={mh.get('multimodal_memory')} "
            f"purge_memory={mh.get('purge_memory')} "
            f"(dry_run_default={mh.get('dry_run_default')}, "
            f"derived_from_dag_cascade={mh.get('derived_from_dag_cascade')})"
        )
    ts = report.get("triage_safety") or {}
    if ts:
        lines.append(
            f"Triage Safety  v{ts.get('version', '0.10.0')}: "
            f"plan_token={ts.get('plan_bound_single_use_token')} "
            f"toctou={ts.get('toctou_checks')} "
            f"unpreviewed_apply_disabled={ts.get('unpreviewed_apply_disabled_default')} "
            f"atomic_claim={ts.get('plan_token_atomic_claim', True)}"
        )
    lines.append("")
    lines.append(rt["summary_ja"])
    lines.append("Routing Rules:")
    for rule in rt["routing_rules"]:
        lines.append(f"  - {rule}")
    return "\n".join(lines)


def _cmd_doctor(args: argparse.Namespace) -> int:
    cfg = _resolve_cfg(args)
    stage3_cfg = load_stage3_config()
    caller_mods = parse_modalities_csv(args.caller_modalities) or ("text",)
    profiles = parse_profiles(args.profiles)
    healthy: Optional[bool] = None
    stage3_healthy: Optional[bool] = None
    if args.check_health:
        main_client = create_client(cfg)
        hc_fn = getattr(main_client, "health_check", None)
        healthy = bool(hc_fn()) if callable(hc_fn) else True
        if stage3_cfg is not None:
            s3 = create_stage3_client(stage3_cfg)
            if s3 is not None:
                s3_hc = getattr(s3, "health_check", None)
                stage3_healthy = bool(s3_hc()) if callable(s3_hc) else True
    report = build_capability_report(
        cfg,
        stage3_cfg=stage3_cfg,
        caller_modalities=caller_mods,
        healthy=healthy,
        stage3_healthy=stage3_healthy,
        loaded_profiles=profiles,
    )
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(_format_doctor_text(report))
    return 0


def _cmd_mcp(args: argparse.Namespace) -> int:
    cfg = _resolve_cfg(args)
    profiles = parse_profiles(args.profiles)
    caller_mods = parse_modalities_csv(args.caller_modalities) or ("text",)
    return run_unified_stdio_server(
        cfg,
        profiles=profiles,
        default_caller_modalities=caller_mods,
        ui_html_path=getattr(args, "ui_html", None),
    )


def build_parser() -> argparse.ArgumentParser:
    """``sys1`` 統合 CLI パーサを構築する。"""
    parser = argparse.ArgumentParser(
        prog="sys1",
        description="System 1 Unified Gateway (4-quadrant capability doctor + unified MCP stdio server)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    for cmd_name, help_text in (
        ("doctor", "現在のモデル能力・4 象限・プライバシー準備状況・推奨設定を診断する"),
        ("capabilities", "doctor のエイリアス（能力診断レポートを表示）"),
    ):
        p_doc = sub.add_parser(cmd_name, help=help_text)
        p_doc.add_argument("--provider", choices=("systemone", "gemini", "mock"), default=None)
        p_doc.add_argument("--endpoint", type=str, default=None)
        p_doc.add_argument("--model", type=str, default=None)
        p_doc.add_argument(
            "--caller-modalities",
            type=str,
            default="text",
            help="呼び出し元エージェントの対応モダリティ（例: text または text,image,pdf）",
        )
        p_doc.add_argument("--profiles", type=str, default="all", help="表示する MCP プロファイル（all / core,memory,gate）")
        p_doc.add_argument("--check-health", action="store_true", help="実エンドポイントへの疎通チェックを実行する")
        p_doc.add_argument("--json", action="store_true", help="JSON 形式で出力する")
        p_doc.set_defaults(func=_cmd_doctor)

    p_mcp = sub.add_parser("mcp", help="全ドメイン統合 MCP stdio サーバーを起動（既定: all = 21 ツール）")
    p_mcp.add_argument("--provider", choices=("systemone", "gemini", "mock"), default=None)
    p_mcp.add_argument("--endpoint", type=str, default=None)
    p_mcp.add_argument("--model", type=str, default=None)
    p_mcp.add_argument(
        "--profiles",
        type=str,
        default="all",
        help="読み込むドメインプロファイル（all または core,memory,gate のカンマ区切り）",
    )
    p_mcp.add_argument(
        "--caller-modalities",
        type=str,
        default="text",
        help="親エージェントの既定モダリティ（例: text または text,image,pdf）",
    )
    p_mcp.add_argument(
        "--ui-html",
        type=str,
        default=None,
        help="任意の MCP Apps 単一 HTML パス（省略時は環境変数 SYS1_UI_HTML_PATH を参照）",
    )
    p_mcp.set_defaults(func=_cmd_mcp)

    # 既存 6 コマンドへの直感的な統一サブコマンド（全フラグをそのまま透過転送）
    sub.add_parser("find", help="未索引フォルダ探索・Git 変化点特定（sys1-find へ転送）", add_help=False)
    sub.add_parser("sort", help="日付なし文書の本文ソート（sys1-sort へ転送）", add_help=False)
    sub.add_parser("triage", help="安全なフォルダ自動仕訳（sys1-triage へ転送）", add_help=False)
    sub.add_parser("curate", help="RAG DB 構築前のお掃除（sys1-curate へ転送）", add_help=False)
    sub.add_parser("undo", help="直前のファイル仕訳を 1 発復元（sys1-find undo へ転送）", add_help=False)
    sub.add_parser("memory", help="条件付き睡眠記憶キュレーション・校正・DAG パージ（sys1-memory へ転送）", add_help=False)
    sub.add_parser("gate", help="校正済みマルチモーダル承認ゲート（sys1-gate へ転送）", add_help=False)
    return parser


def _dispatch_passthrough(command: str, rest: Sequence[str]) -> Optional[int]:
    """統一 CLI エイリアスを既存の専用 CLI エントリーポイントへ透過転送する。"""
    args = list(rest)
    if command == "find":
        from .cli import main as find_main

        return int(find_main(args))
    if command == "sort":
        from .cli import main_sort

        return int(main_sort(args))
    if command == "triage":
        from .cli import main_triage

        return int(main_triage(args))
    if command == "curate":
        from .cli import main_curate

        return int(main_curate(args))
    if command == "undo":
        from .cli import main as find_main

        return int(find_main(["undo", *args]))
    if command == "memory":
        from systemone_memory.cli import main as memory_main

        return int(memory_main(args))
    if command == "gate":
        from systemone_gate.cli import main as gate_main

        return int(gate_main(args))
    return None


def main(argv: Optional[Sequence[str]] = None) -> int:
    """``sys1`` CLI エントリポイント。"""
    _force_utf8_console()
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if raw_argv and raw_argv[0] in ("find", "sort", "triage", "curate", "undo", "memory", "gate"):
        rc = _dispatch_passthrough(raw_argv[0], raw_argv[1:])
        return 0 if rc is None else rc
    parser = build_parser()
    args = parser.parse_args(raw_argv)
    try:
        return int(args.func(args))
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
