# -*- coding: utf-8 -*-
"""systemone-gate の MCP stdio サーバー（6 ツール、TDQS 6 次元準拠、v0.9.0）。

- gate_init_bundle   : 自然文の承認基準から SHA-256 署名済みバンドル JSON を作成（dry_run 既定）
- gate_evaluate      : バンドルまたはアドホック自然文 criteria で審査し、ux_summary と Trust Certificate を返す（読み取り専用）
- gate_calibrate     : ラベル付き実績と赤入れ根拠から Conformal 校正・任意 L2 昇格（dry_run 既定）
- gate_teach         : 一言理由付き赤入れを記憶ストアへ記録（dry_run 既定、dry_run=false で書込）
- gate_trust_report  : バンドルの校正・成熟度・ルール・根拠の要約（読み取り専用）
- gate_undo          : 直近の Gate 書込み（shadow / bundle / teach / sleep）を巻き戻す

起動: sys1 mcp --profiles all（推奨）または sys1-gate mcp
"""

from __future__ import annotations

import json
import sys
from typing import Any, Dict, List, Optional

from .ops import (
    GateOpsError,
    build_request_from_dict,
    calibrate_bundle,
    evaluate_adhoc_criteria,
    evaluate_request,
    init_bundle,
    load_bundle,
    teach,
    trust_report,
    undo,
)

MCP_PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "systemone-gate", "version": "0.10.0"}

TOOLS_SCHEMA: List[Dict[str, Any]] = [
    {
        "name": "gate_init_bundle",
        "description": (
            "Purpose: create a canonical SHA-256 signed p4-bundle-1.0 JSON file from plain natural-language "
            "approval criteria, optional hard-reject/defer keywords, and policy notes without hand-authoring JSON. "
            "Inputs: bundle_id (short name), criteria (1+ natural-language approval checks), optional prohibitions "
            "(Layer 1 instant REJECT keywords), defer_keywords (Layer 1 DEFER keywords), evidence_notes, "
            "document_description, include_ood_check (default true), alpha_primary (default 0.05), "
            "maturity_level (default 'L1_SHADOW'; L2/L3 blocked until calibrated), out_path (required when "
            "dry_run=false), and dry_run (default true). "
            "Outputs: JSON with dry_run, written, bundle_id, bundle_hash, default_evidence_id, n_min_for_l2, "
            "bundle object, ux_summary, and next_step_hint. "
            "Constraints: safe dry-run preview by default; writes disk only with dry_run=false and out_path "
            "(backup recorded for gate_undo); rejects secret-like keys and rejects uncalibrated L2/L3 initialization. "
            "Errors: empty bundle_id/criteria, invalid alpha/maturity, or missing out_path with dry_run=false "
            "raises GateOpsError/ValueError. "
            "Example: {\"bundle_id\":\"expense_v1\",\"criteria\":[\"Receipt shows date and amount\","
            "\"Total is within 50000 JPY\"],\"prohibitions\":[\"TEST_ONLY\"],\"out_path\":\"expense_bundle.json\","
            "\"dry_run\":true}."
        ),
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "bundle_id": {"type": "string", "description": "Short identifier for the gate bundle (e.g. 'expense_v1')."},
                "criteria": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "1 or more natural-language approval requirements checked in Layer 1.5.",
                },
                "prohibitions": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional keywords that trigger instant Layer 1 REJECT.",
                    "default": [],
                },
                "defer_keywords": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional keywords that trigger instant Layer 1 DEFER for human review.",
                    "default": [],
                },
                "evidence_notes": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional policy names/references recorded in evidence_manifest.",
                    "default": [],
                },
                "document_description": {
                    "type": "string",
                    "description": "Plain description of expected documents for the OOD check (e.g. 'expense receipt').",
                    "default": "",
                },
                "include_ood_check": {
                    "type": "boolean",
                    "description": "Include is_review_document OOD gate check (default true).",
                    "default": True,
                },
                "alpha_primary": {
                    "type": "number",
                    "description": "Target false-approval upper bound alpha in (0, 1) (default 0.05; n_min=19).",
                    "default": 0.05,
                },
                "alpha_secondary": {
                    "type": "number",
                    "description": "Secondary stricter alpha bound in (0, 1) (default 0.01).",
                    "default": 0.01,
                },
                "maturity_level": {
                    "type": "string",
                    "enum": ["L0", "L0_INITIAL", "L1", "L1_SHADOW"],
                    "description": "Initial maturity level (default 'L1_SHADOW'; never L2/L3 before calibration).",
                    "default": "L1_SHADOW",
                },
                "scope": {"type": "object", "description": "Optional MaturityScope metadata."},
                "out_path": {"type": "string", "description": "Output JSON path (required when dry_run=false)."},
                "dry_run": {
                    "type": "boolean",
                    "description": "If true (default), return preview without writing disk. Set false to save.",
                    "default": True,
                },
            },
            "required": ["bundle_id", "criteria"],
        },
    },
    {
        "name": "gate_evaluate",
        "description": (
            "Purpose: evaluate one approval-gate request using either a saved calibrated bundle (bundle_path) or "
            "an ad-hoc natural-language criteria list (L0 preview, never auto-approves), returning GateDecision, "
            "friendly ux_summary, caller_handoff, and Trust Certificate (APPROVE/REJECT/DEFER). "
            "Inputs: request object (case_id, text, optional attachments as path strings like ['receipt.jpg'] or "
            "{path, kind?, mime_type?} with auto extension inference, evidence_ids, scope, sensitivity, "
            "privacy_mode, metadata), EITHER bundle_path OR criteria (list of plain strings for L0 quick check), "
            "optional prohibitions (for ad-hoc L0), answers (offline replay), live (default false; true invokes "
            "the active System 1 decider), and escalation_mode ('caller' default, 'internal', or 'none'). "
            "Outputs: JSON with action, ux_badge, ux_summary, caller_handoff, route_layer, score, threshold, "
            "reasons, certificate, and criterion_results (in ad-hoc L0 mode). "
            "Constraints: read-only on disk; ad-hoc L0 always fails closed to DEFER; missing answers with "
            "live=false, unsupported media modalities, or cloud deciders in strict_privacy mode all fail closed "
            "to DEFER; no API keys or secrets are emitted. "
            "Errors: missing both bundle_path and criteria, invalid bundle/hash, missing attachment, or unknown "
            "privacy_mode/escalation_mode raises BundleValidationError/GateOpsError/ValueError. "
            "Example: {\"criteria\":[\"Receipt shows date and amount\",\"Total <= 50000 JPY\"],"
            "\"request\":{\"case_id\":\"c1\",\"text\":\"Expense claim\",\"attachments\":[\"receipt.jpg\"]},"
            "\"live\":true,\"escalation_mode\":\"caller\"}."
        ),
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "bundle_path": {
                    "type": "string",
                    "description": "Path to a validated p4-bundle-1.0 JSON file (omit when using ad-hoc criteria).",
                },
                "criteria": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Ad-hoc natural-language checks for instant L0 preview when bundle_path is omitted (always DEFER; never auto-approves).",
                },
                "prohibitions": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional Layer 1 REJECT keywords used only with ad-hoc criteria.",
                    "default": [],
                },
                "request": {
                    "type": "object",
                    "description": "GateRequest fields: case_id (required), text, attachments (bare file paths or {path, kind?, mime_type?}), evidence_ids, scope, sensitivity, privacy_mode, metadata.",
                    "properties": {
                        "case_id": {"type": "string"},
                        "text": {"type": "string"},
                        "attachments": {
                            "type": "array",
                            "items": {
                                "anyOf": [
                                    {"type": "string"},
                                    {"type": "object"},
                                ]
                            },
                        },
                        "evidence_ids": {"type": "array", "items": {"type": "string"}},
                        "scope": {"type": "object"},
                        "sensitivity": {"type": "string", "default": "internal"},
                        "privacy_mode": {
                            "type": "string",
                            "enum": ["standard", "strict_privacy", "local_only"],
                            "default": "standard",
                        },
                        "metadata": {"type": "object"},
                    },
                    "required": ["case_id"],
                },
                "answers": {"type": "object", "description": "Optional static oracle answers by stage (L1.5/L2) for offline replay."},
                "live": {
                    "type": "boolean",
                    "description": "Set true to invoke the active System 1 decider (default false = offline deterministic).",
                    "default": False,
                },
                "escalation_mode": {
                    "type": "string",
                    "enum": ["caller", "internal", "none"],
                    "description": "Live Layer 2 escalation policy: 'caller' (default; hands off to caller VLM/human), 'internal' (GATE_SYSTEM2_* VLM), or 'none'.",
                    "default": "caller",
                },
            },
            "required": ["request"],
        },
    },
    {
        "name": "gate_calibrate",
        "description": (
            "Purpose: fit an asymmetric Conformal false-approval threshold on labeled shadow/calibration data, "
            "optionally sync active non-confidential gate_teach entries from FileMemoryStore into evidence_manifest, "
            "and optionally promote an L1_SHADOW bundle to L2_LIMITED_AUTO once n >= n_min(alpha). "
            "Inputs: bundle_path, samples (array of {score/risk_score, unsafe/label}) and/or samples_path "
            "(JSON or JSONL file, e.g. labeled shadow_log.jsonl), optional store_dir (FileMemoryStore to sync "
            "teachings), alpha (defaults to bundle alpha_primary), reject_threshold, promote_to_l2 (default false), "
            "and dry_run (default true). "
            "Outputs: JSON with dry_run, applied, calibrated, n_samples, n_min_required, samples_needed, "
            "threshold_lambda, empirical_calibration_risk, coverage_calibration, synced_teach_entries, "
            "maturity_before/after, bundle_hash_before/after, ux_summary, and next_step_hint. "
            "Constraints: fail-closed when n < n_min(alpha) (never promotes); safe dry-run preview by default; "
            "writes disk only with dry_run=false and records an undo backup for gate_undo. "
            "Errors: missing/invalid bundle or unreadable samples_path raises BundleValidationError/GateOpsError. "
            "Example: {\"bundle_path\":\"expense_bundle.json\",\"samples_path\":\"labeled_shadow.jsonl\","
            "\"store_dir\":\"gate_store\",\"promote_to_l2\":true,\"dry_run\":true}."
        ),
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "bundle_path": {"type": "string", "description": "Path to an existing validated p4-bundle JSON file."},
                "samples": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": "Labeled calibration records ({score, unsafe} or {certificate, label}).",
                },
                "samples_path": {
                    "type": "string",
                    "description": "Path to JSON array or JSONL file (e.g. labeled shadow_log.jsonl).",
                },
                "store_dir": {
                    "type": "string",
                    "description": "Optional FileMemoryStore directory to sync active non-confidential gate_teach entries.",
                },
                "alpha": {"type": "number", "description": "Optional target FAR upper bound alpha in (0, 1)."},
                "reject_threshold": {"type": "number", "description": "Optional high-risk auto-REJECT score threshold."},
                "promote_to_l2": {
                    "type": "boolean",
                    "description": "If true and n >= n_min(alpha) is admissible, promote L1_SHADOW to L2_LIMITED_AUTO.",
                    "default": False,
                },
                "dry_run": {
                    "type": "boolean",
                    "description": "If true (default), preview calibration without modifying bundle_path.",
                    "default": True,
                },
            },
            "required": ["bundle_path"],
        },
    },
    {
        "name": "gate_teach",
        "description": (
            "Purpose: record a human correction with a one-line rationale (RART) as a bitemporal memory entry "
            "through the Paper 3 FileMemoryStore manifest, optionally applying it. "
            "Inputs: store_dir (memory store directory), text (rule/fact), rationale (one-line reason), source "
            "(reviewer/session id), optional topic, sensitivity (public/internal/confidential/personal), "
            "valid_from (ISO8601), supersedes (entry IDs), dry_run (default true). "
            "Outputs: dry_run=true returns a preview and ux_summary without writing; dry_run=false returns "
            "applied manifest summary, ux_summary, and an undo hint; existing entry IDs are not overwritten. "
            "Constraints: write operations require dry_run=false explicitly; journaled and reversible with gate_undo; "
            "secrets must never be placed in text/rationale. "
            "Errors: empty text or invalid sensitivity/fields raise ValueError; stale store revision raises "
            "StaleRevisionError from the memory store. "
            "Example: {\"store_dir\":\"store\",\"text\":\"押印必須\",\"rationale\":\"押印なしは否認\","
            "\"source\":\"reviewer-1\",\"dry_run\":true}."
        ),
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "store_dir": {"type": "string", "description": "Memory store directory."},
                "text": {"type": "string", "description": "Rule or fact text to store."},
                "rationale": {"type": "string", "description": "One-line human rationale (RART)."},
                "source": {"type": "string", "description": "Reviewer or session identifier."},
                "topic": {"type": "string", "description": "Optional topic tag to group related gate rules.", "default": ""},
                "sensitivity": {
                    "type": "string",
                    "description": "Sensitivity level (public, internal, confidential, or personal; default internal).",
                    "default": "internal",
                },
                "valid_from": {"type": "string", "description": "ISO8601 valid-from timestamp (optional)."},
                "supersedes": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional list of older memory entry IDs superseded by this teaching.",
                    "default": [],
                },
                "dry_run": {"type": "boolean", "description": "Default true (preview only). Set false to apply.", "default": True},
            },
            "required": ["store_dir", "text", "rationale", "source"],
        },
    },
    {
        "name": "gate_trust_report",
        "description": (
            "Purpose: summarize the trust state of a gatekeeper bundle: conformal alpha/threshold/n_calibration, "
            "maturity policy and SPRT settings, rule/question/evidence counts and confidential evidence count. "
            "Inputs: bundle_path (validated p4-bundle JSON). "
            "Outputs: JSON summary with bundle_id, bundle_hash, conformal, maturity, checks, providers, "
            "ux_summary, and next_step_hint. "
            "Constraints: read-only, no network, no secrets; bundle hash must validate. "
            "Errors: missing/invalid bundle raises BundleValidationError or GateOpsError. "
            "Example: {\"bundle_path\":\"bundle.json\"}."
        ),
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {"bundle_path": {"type": "string", "description": "Path to a validated p4-bundle JSON file."}},
            "required": ["bundle_path"],
        },
    },
    {
        "name": "gate_undo",
        "description": (
            "Purpose: revert the most recent gatekeeper write: a shadow log append, bundle init/calibrate file "
            "write (via .sys1_gate_undo.json), or the latest gate memory-store manifest application. Use "
            "undo_triage for file-move rollbacks and undo_memory for general sleep-memory store rollbacks. "
            "Inputs: store_dir (directory holding .sys1_gate_undo.json, shadow_log.jsonl, bundle.json, or FileMemoryStore). "
            "Outputs: JSON with restored count, op kind, and ux_summary; returns restored=0 when nothing can be undone. "
            "Constraints: does not recover physical deletions (purge_memory); read-only when no journal entry exists; no network. "
            "Errors: invalid store directory or malformed journal raises GateOpsError/OSError. "
            "Example: {\"store_dir\":\"store\"}."
        ),
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {"store_dir": {"type": "string", "description": "Directory containing gate journals, bundle, or memory store."}},
            "required": ["store_dir"],
        },
    },
]


def execute_tool(name: str, arguments: Dict[str, Any], cfg: Optional[Any] = None) -> Dict[str, Any]:
    """MCP ツールを実行して構造化結果を返す。``cfg`` 指定時は `.env` 再読込を避けてその設定を使う。"""
    if name == "gate_init_bundle":
        dry_run = bool(arguments.get("dry_run", True))
        return init_bundle(
            bundle_id=str(arguments.get("bundle_id", "")),
            criteria=list(arguments.get("criteria") or []),
            prohibitions=list(arguments.get("prohibitions") or []),
            defer_keywords=list(arguments.get("defer_keywords") or []),
            evidence_notes=list(arguments.get("evidence_notes") or []),
            document_description=str(arguments.get("document_description", "")),
            include_ood_check=bool(arguments.get("include_ood_check", True)),
            alpha_primary=float(arguments.get("alpha_primary", 0.05)),
            alpha_secondary=float(arguments.get("alpha_secondary", 0.01)),
            maturity_level=str(arguments.get("maturity_level", "L1_SHADOW")),
            scope=arguments.get("scope") if isinstance(arguments.get("scope"), dict) else None,
            out_path=arguments.get("out_path"),
            apply=not dry_run,
        )
    if name == "gate_evaluate":
        req = build_request_from_dict(arguments.get("request") or {})
        answers = arguments.get("answers") if isinstance(arguments.get("answers"), dict) else None
        live = bool(arguments.get("live", False))
        esc_raw = str(arguments.get("escalation_mode", "caller")).strip().lower()
        if esc_raw not in ("caller", "internal", "none"):
            raise ValueError(f"Unsupported escalation_mode={esc_raw!r}. Use caller, internal, or none.")
        raw_bundle_path = str(arguments.get("bundle_path") or "").strip()
        raw_criteria = arguments.get("criteria")
        if raw_bundle_path:
            bundle = load_bundle(raw_bundle_path)
            return evaluate_request(
                bundle,
                req,
                answers,
                live=live,
                escalation_mode=esc_raw,  # type: ignore[arg-type]
                cfg=cfg,
            )
        if isinstance(raw_criteria, list) and any(str(c).strip() for c in raw_criteria):
            return evaluate_adhoc_criteria(
                [str(c) for c in raw_criteria],
                req,
                answers,
                prohibitions=list(arguments.get("prohibitions") or []),
                live=live,
                escalation_mode=esc_raw,  # type: ignore[arg-type]
                cfg=cfg,
            )
        raise GateOpsError("Either bundle_path or non-empty criteria must be provided to gate_evaluate.")
    if name == "gate_calibrate":
        dry_run = bool(arguments.get("dry_run", True))
        raw_samples = arguments.get("samples")
        samples_list = list(raw_samples) if isinstance(raw_samples, list) else None
        alpha_val = arguments.get("alpha")
        rej_val = arguments.get("reject_threshold")
        return calibrate_bundle(
            str(arguments["bundle_path"]),
            samples=samples_list,
            samples_path=arguments.get("samples_path"),
            store_dir=arguments.get("store_dir"),
            alpha=float(alpha_val) if alpha_val is not None else None,
            reject_threshold=float(rej_val) if rej_val is not None else None,
            promote_to_l2=bool(arguments.get("promote_to_l2", False)),
            apply=not dry_run,
        )
    if name == "gate_teach":
        dry_run = bool(arguments.get("dry_run", True))
        return teach(
            str(arguments["store_dir"]),
            text=str(arguments["text"]),
            rationale=str(arguments["rationale"]),
            source=str(arguments["source"]),
            topic=str(arguments.get("topic", "")),
            sensitivity=str(arguments.get("sensitivity", "internal")),
            valid_from=arguments.get("valid_from"),
            supersedes=list(arguments.get("supersedes") or []),
            apply=not dry_run,
        )
    if name == "gate_trust_report":
        return trust_report(load_bundle(str(arguments["bundle_path"])))
    if name == "gate_undo":
        return undo(str(arguments["store_dir"]))
    raise ValueError(f"Unknown tool: {name}")


def handle_jsonrpc_message(message: Dict[str, Any], cfg: Optional[Any] = None) -> Optional[Dict[str, Any]]:
    """JSON-RPC メッセージを処理する（通知は None）。"""
    method = message.get("method")
    msg_id = message.get("id")
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": SERVER_INFO,
            },
        }
    if method == "notifications/initialized":
        return None
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOLS_SCHEMA}}
    if method == "tools/call":
        params = message.get("params") or {}
        try:
            content = execute_tool(str(params.get("name")), params.get("arguments") or {}, cfg=cfg)
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {"content": [{"type": "text", "text": json.dumps(content, ensure_ascii=False)}]},
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32603, "message": f"{type(exc).__name__}: {exc}"},
            }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {}}
    return {
        "jsonrpc": "2.0",
        "id": msg_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def run_stdio_server(cfg: Optional[Any] = None) -> int:
    """標準入出力で JSON-RPC を処理する（MCP stdio は UTF-8 固定）。"""
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        rec = getattr(stream, "reconfigure", None)
        if rec is not None:
            try:
                rec(encoding="utf-8", errors="replace")
            except (ValueError, OSError):
                pass
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            continue
        response = handle_jsonrpc_message(message, cfg=cfg)
        if response is not None:
            sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            sys.stdout.flush()
    return 0
