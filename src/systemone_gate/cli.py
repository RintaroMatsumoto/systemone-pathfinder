# -*- coding: utf-8 -*-
"""`sys1-gate` CLI: 判定評価・Shadow 監査・Trust Certificate 確認・睡眠整理・Undo・MCP。

使い方:
    sys1-gate evaluate --bundle bundle.json --request request.json [--answers answers.json]
    sys1-gate shadow --bundle bundle.json --request request.json --store ./store [--apply]
    sys1-gate cert --decision decision.json
    sys1-gate sleep --store ./store [--apply] [--as-of 2026-12-31]
    sys1-gate undo --store ./store
    sys1-gate mcp
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Optional, Sequence

from .bundle import BundleValidationError
from .ops import (
    GateOpsError,
    build_request_from_dict,
    evaluate_request,
    load_bundle,
    shadow_record,
    sleep_hygiene,
    teach,
    trust_report,
    undo,
)


def _force_utf8() -> None:
    for stream in (sys.stdout, sys.stderr):
        rec = getattr(stream, "reconfigure", None)
        if rec is not None:
            try:
                rec(encoding="utf-8", errors="replace")
            except (ValueError, OSError):
                pass


def _read_json(path: Path) -> Any:
    if not path.is_file():
        raise GateOpsError(f"file not found: {path.name}")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise GateOpsError(f"invalid JSON ({path.name}): {exc}") from exc


def _emit(payload: Any, as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(payload, ensure_ascii=False))


def _cmd_evaluate(args: argparse.Namespace) -> int:
    bundle = load_bundle(args.bundle)
    req = build_request_from_dict(_read_json(args.request))
    answers = _read_json(args.answers) if args.answers else None
    decision = evaluate_request(
        bundle,
        req,
        answers,
        live=bool(args.live),
        escalation_mode=args.escalation_mode,
    )
    _emit(decision, args.json)
    return 0


def _cmd_shadow(args: argparse.Namespace) -> int:
    bundle = load_bundle(args.bundle)
    req = build_request_from_dict(_read_json(args.request))
    answers = _read_json(args.answers) if args.answers else None
    res = shadow_record(
        bundle,
        req,
        answers,
        args.store,
        apply=bool(args.apply),
        live=bool(args.live),
        escalation_mode=args.escalation_mode,
    )
    _emit(res, args.json)
    return 0


def _cmd_cert(args: argparse.Namespace) -> int:
    data = _read_json(args.decision)
    cert = data.get("certificate") if isinstance(data, dict) and isinstance(data.get("certificate"), dict) else data
    if not isinstance(cert, dict):
        raise GateOpsError("decision JSON does not contain a certificate object")
    summary = {
        "certificate_version": cert.get("certificate_version"),
        "decision_id": cert.get("decision_id"),
        "action": cert.get("action"),
        "route_layer": cert.get("route_layer"),
        "maturity": cert.get("maturity"),
        "conformal": cert.get("conformal"),
        "ood": cert.get("ood"),
        "escalation": cert.get("escalation"),
        "privacy": cert.get("privacy"),
        "bundle_hash": cert.get("bundle_hash"),
        "rationale": cert.get("rationale"),
    }
    _emit(summary, args.json)
    return 0


def _cmd_sleep(args: argparse.Namespace) -> int:
    res = sleep_hygiene(args.store, apply=bool(args.apply), as_of=args.as_of)
    _emit(res, args.json)
    return 0


def _cmd_teach(args: argparse.Namespace) -> int:
    res = teach(
        args.store,
        text=args.text,
        rationale=args.rationale,
        source=args.source,
        topic=args.topic,
        sensitivity=args.sensitivity,
        valid_from=args.valid_from,
        supersedes=args.supersedes or [],
        apply=bool(args.apply),
    )
    _emit(res, args.json)
    return 0


def _cmd_undo(args: argparse.Namespace) -> int:
    res = undo(args.store)
    _emit(res, args.json)
    return 0 if int(res.get("restored", 0)) > 0 else 1


def _cmd_report(args: argparse.Namespace) -> int:
    bundle = load_bundle(args.bundle)
    _emit(trust_report(bundle), args.json)
    return 0


def build_parser() -> argparse.ArgumentParser:
    """CLI パーサを構築する。"""
    parser = argparse.ArgumentParser(prog="sys1-gate", description="Calibrated Multimodal Decision Gatekeeper (Layer 2)")
    sub = parser.add_subparsers(dest="command", required=True)

    p_eval = sub.add_parser("evaluate", help="バンドルとリクエストを評価し GateDecision JSON を返す（読み取り専用）")
    p_eval.add_argument("--bundle", type=Path, required=True)
    p_eval.add_argument("--request", type=Path, required=True)
    p_eval.add_argument("--answers", type=Path, default=None, help="静的な oracle answers JSON（任意）")
    p_eval.add_argument("--live", action="store_true", help=".env のデシジョンモデルをライブ呼び出しする")
    p_eval.add_argument(
        "--escalation-mode",
        choices=("caller", "internal", "none"),
        default="caller",
        help="ライブ実行時の Layer 2 エスカレーション方針（既定: caller）",
    )
    p_eval.add_argument("--json", action="store_true")
    p_eval.set_defaults(func=_cmd_evaluate)

    p_shadow = sub.add_parser("shadow", help="Shadow 評価。既定は dry-run、--apply で監査ログへ追記")
    p_shadow.add_argument("--bundle", type=Path, required=True)
    p_shadow.add_argument("--request", type=Path, required=True)
    p_shadow.add_argument("--store", type=Path, required=True)
    p_shadow.add_argument("--answers", type=Path, default=None)
    p_shadow.add_argument("--live", action="store_true", help=".env のデシジョンモデルをライブ呼び出しする")
    p_shadow.add_argument(
        "--escalation-mode",
        choices=("caller", "internal", "none"),
        default="caller",
        help="ライブ実行時の Layer 2 エスカレーション方針（既定: caller）",
    )
    p_shadow.add_argument("--apply", action="store_true")
    p_shadow.add_argument("--json", action="store_true")
    p_shadow.set_defaults(func=_cmd_shadow)

    p_cert = sub.add_parser("cert", help="GateDecision JSON から Trust Certificate の要約を表示する")
    p_cert.add_argument("--decision", type=Path, required=True)
    p_cert.add_argument("--json", action="store_true")
    p_cert.set_defaults(func=_cmd_cert)

    p_sleep = sub.add_parser("sleep", help="記憶ストアの決定論的睡眠整理（既定 dry-run、--apply で適用）")
    p_sleep.add_argument("--store", type=Path, required=True)
    p_sleep.add_argument("--as-of", type=str, default=None)
    p_sleep.add_argument("--apply", action="store_true")
    p_sleep.add_argument("--json", action="store_true")
    p_sleep.set_defaults(func=_cmd_sleep)

    p_teach = sub.add_parser("teach", help="一言理由付き赤入れを記憶ストアへ記録（既定 dry-run、--apply で適用）")
    p_teach.add_argument("--store", type=Path, required=True)
    p_teach.add_argument("--text", type=str, required=True)
    p_teach.add_argument("--rationale", type=str, required=True)
    p_teach.add_argument("--source", type=str, required=True)
    p_teach.add_argument("--topic", type=str, default="")
    p_teach.add_argument("--sensitivity", type=str, default="internal")
    p_teach.add_argument("--valid-from", type=str, default=None)
    p_teach.add_argument("--supersedes", nargs="*", default=None)
    p_teach.add_argument("--apply", action="store_true")
    p_teach.add_argument("--json", action="store_true")
    p_teach.set_defaults(func=_cmd_teach)

    p_undo = sub.add_parser("undo", help="直近の Gate 書込み（shadow/teach/sleep）を巻き戻す")
    p_undo.add_argument("--store", type=Path, required=True)
    p_undo.add_argument("--json", action="store_true")
    p_undo.set_defaults(func=_cmd_undo)

    p_report = sub.add_parser("trust-report", help="バンドルの較正・成熟度・根拠サマリを表示する（読み取り専用）")
    p_report.add_argument("--bundle", type=Path, required=True)
    p_report.add_argument("--json", action="store_true")
    p_report.set_defaults(func=_cmd_report)

    p_mcp = sub.add_parser("mcp", help="MCP stdio サーバーを起動（4 ツール）")
    p_mcp.set_defaults(func=lambda a: _run_mcp())
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    """CLI エントリーポイント。"""
    _force_utf8()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (GateOpsError, BundleValidationError, ValueError) as exc:
        print(f"error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


def _run_mcp() -> int:
    from .mcp_server import run_stdio_server
    return run_stdio_server()


if __name__ == "__main__":
    raise SystemExit(main())
