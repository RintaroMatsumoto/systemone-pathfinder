# -*- coding: utf-8 -*-
"""`sys1-gate` CLI: バンドル作成・判定評価・Shadow 監査・校正昇格・Trust Certificate 確認・睡眠整理・Undo・MCP。

使い方:
    sys1-gate init --id expense_v1 --criteria "日付と金額が明記" --criteria "5万円以内" --out bundle.json [--apply]
    sys1-gate evaluate --bundle bundle.json --request request.json [--answers answers.json] [--live]
    sys1-gate evaluate --criteria "日付と金額が明記" --attach receipt.jpg --text "精算申請" --live
    sys1-gate shadow --bundle bundle.json --request request.json --store ./store [--apply]
    sys1-gate calibrate --bundle bundle.json --samples labeled_shadow.jsonl [--store ./store] [--promote-to-l2] [--apply]
    sys1-gate cert --decision decision.json
    sys1-gate sleep --store ./store [--apply] [--as-of 2026-12-31]
    sys1-gate teach --store ./store --text "..." --rationale "..." --source reviewer [--apply]
    sys1-gate undo --store ./store
    sys1-gate trust-report --bundle bundle.json
    sys1-gate mcp
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, Optional, Sequence

from .bundle import BundleValidationError
from .ops import (
    GateOpsError,
    build_request_from_dict,
    calibrate_bundle,
    evaluate_adhoc_criteria,
    evaluate_request,
    init_bundle,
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
        if isinstance(payload, dict) and payload.get("ux_summary"):
            print(payload["ux_summary"])
            hint = payload.get("next_step_hint")
            if hint:
                print(f"次のステップ: {hint}")
        else:
            print(json.dumps(payload, ensure_ascii=False))


def _cmd_init(args: argparse.Namespace) -> int:
    res = init_bundle(
        bundle_id=args.id,
        criteria=args.criteria or [],
        prohibitions=args.prohibit or [],
        defer_keywords=args.defer_keyword or [],
        evidence_notes=args.evidence or [],
        document_description=args.doc_desc,
        include_ood_check=not bool(args.no_ood_check),
        alpha_primary=float(args.alpha),
        maturity_level=args.maturity,
        out_path=args.out,
        apply=bool(args.apply),
        channel="cli",
    )
    _emit(res, args.json)
    return 0


def _cmd_evaluate(args: argparse.Namespace) -> int:
    if args.request is not None:
        req = build_request_from_dict(_read_json(args.request))
    else:
        req_dict: Dict[str, Any] = {
            "case_id": args.case_id,
            "text": args.text or "",
            "attachments": [str(p) for p in (args.attach or [])],
            "privacy_mode": args.privacy_mode,
        }
        if not req_dict["text"] and not req_dict["attachments"]:
            raise GateOpsError("Provide --request <json> OR at least one of --text / --attach.")
        req = build_request_from_dict(req_dict)

    answers = _read_json(args.answers) if args.answers else None
    if args.bundle is not None:
        bundle = load_bundle(args.bundle)
        decision = evaluate_request(
            bundle,
            req,
            answers,
            live=bool(args.live),
            escalation_mode=args.escalation_mode,
        )
    elif args.criteria:
        decision = evaluate_adhoc_criteria(
            args.criteria,
            req,
            answers,
            prohibitions=args.prohibit or [],
            live=bool(args.live),
            escalation_mode=args.escalation_mode,
        )
    else:
        raise GateOpsError("Provide --bundle <bundle.json> OR --criteria '<check>' (repeatable).")
    _emit(decision, args.json)
    return 0


def _cmd_calibrate(args: argparse.Namespace) -> int:
    res = calibrate_bundle(
        args.bundle,
        samples_path=args.samples,
        store_dir=args.store,
        alpha=args.alpha,
        reject_threshold=args.reject_threshold,
        promote_to_l2=bool(args.promote_to_l2),
        apply=bool(args.apply),
        channel="cli",
    )
    _emit(res, args.json)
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
    res = sleep_hygiene(args.store, apply=bool(args.apply), as_of=args.as_of, channel="cli")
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
        channel="cli",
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

    p_init = sub.add_parser("init", help="自然文の承認条件から SHA-256 署名済み bundle.json を作成（既定 dry-run）")
    p_init.add_argument("--id", type=str, required=True, help="バンドル識別子（例: expense_v1）")
    p_init.add_argument("--criteria", action="append", required=True, help="自然文の承認条件（複数回指定可）")
    p_init.add_argument("--prohibit", action="append", default=None, help="Layer 1 即時差戻しキーワード（複数回指定可）")
    p_init.add_argument("--defer-keyword", action="append", default=None, help="Layer 1 要確認キーワード（複数回指定可）")
    p_init.add_argument("--evidence", action="append", default=None, help="参照規程・根拠メモ（複数回指定可）")
    p_init.add_argument("--doc-desc", type=str, default="", help="対象文書の説明（OOD 判定用）")
    p_init.add_argument("--no-ood-check", action="store_true", help="OOD チェック質問を含めない")
    p_init.add_argument("--alpha", type=float, default=0.05, help="目標誤承認率上界 alpha（既定: 0.05）")
    p_init.add_argument("--maturity", choices=("L0", "L0_INITIAL", "L1", "L1_SHADOW"), default="L1_SHADOW")
    p_init.add_argument("--out", type=Path, default=None, help="保存先 JSON パス（--apply 時は必須）")
    p_init.add_argument("--apply", action="store_true", help="実際にファイルへ書き込む（既定はプレビューのみ）")
    p_init.add_argument("--json", action="store_true")
    p_init.set_defaults(func=_cmd_init)

    p_eval = sub.add_parser("evaluate", help="バンドルまたは --criteria でリクエストを評価（読み取り専用）")
    p_eval.add_argument("--bundle", type=Path, default=None, help="bundle.json（未指定時は --criteria で L0 お試し審査）")
    p_eval.add_argument("--criteria", action="append", default=None, help="アドホック L0 お試し条件（複数回指定可・常に安全側 DEFER）")
    p_eval.add_argument("--prohibit", action="append", default=None, help="アドホック L0 時の即時差戻しキーワード")
    p_eval.add_argument("--request", type=Path, default=None, help="request.json（未指定時は --text / --attach から構築）")
    p_eval.add_argument("--case-id", type=str, default="case_cli", help="--request 省略時の案件 ID")
    p_eval.add_argument("--text", type=str, default="", help="--request 省略時の申請テキスト")
    p_eval.add_argument("--attach", action="append", default=None, help="--request 省略時の添付ファイルパス（複数回指定可）")
    p_eval.add_argument("--privacy-mode", choices=("standard", "strict_privacy", "local_only"), default="standard")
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

    p_cal = sub.add_parser("calibrate", help="ラベル付き実績から Conformal 校正・赤入れ同期・任意 L2 昇格（既定 dry-run）")
    p_cal.add_argument("--bundle", type=Path, required=True, help="更新対象の bundle.json")
    p_cal.add_argument("--samples", type=Path, default=None, help="ラベル付き校正 JSON / JSONL ファイル")
    p_cal.add_argument("--store", type=Path, default=None, help="赤入れ根拠を同期する FileMemoryStore ディレクトリ")
    p_cal.add_argument("--alpha", type=float, default=None, help="目標誤承認上界 alpha 上書き")
    p_cal.add_argument("--reject-threshold", type=float, default=None, help="高リスク自動差戻し閾値（任意）")
    p_cal.add_argument("--promote-to-l2", action="store_true", help="n >= n_min(alpha) 適合時に L1 -> L2 昇格する")
    p_cal.add_argument("--apply", action="store_true", help="実際に bundle.json を更新する（Undo 記録付き）")
    p_cal.add_argument("--json", action="store_true")
    p_cal.set_defaults(func=_cmd_calibrate)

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

    p_undo = sub.add_parser("undo", help="直近の Gate 書込み（shadow / bundle / teach / sleep）を巻き戻す")
    p_undo.add_argument("--store", type=Path, required=True)
    p_undo.add_argument("--json", action="store_true")
    p_undo.set_defaults(func=_cmd_undo)

    p_report = sub.add_parser("trust-report", help="バンドルの校正・成熟度・根拠サマリを表示する（読み取り専用）")
    p_report.add_argument("--bundle", type=Path, required=True)
    p_report.add_argument("--json", action="store_true")
    p_report.set_defaults(func=_cmd_report)

    p_mcp = sub.add_parser("mcp", help="MCP stdio サーバーを起動（6 ツール）")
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
