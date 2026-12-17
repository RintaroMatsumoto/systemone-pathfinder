# -*- coding: utf-8 -*-
"""systemone-gate の MCP stdio サーバー（4 ツール、TDQS 6 次元準拠）。

- gate_evaluate      : バンドルとリクエストから GateDecision と Trust Certificate を生成（読み取り専用）
- gate_teach         : 一言理由付き赤入れを記憶ストアへ記録（dry_run 既定、apply 明示時のみ書込）
- gate_trust_report  : バンドルの校正・成熟度・ルール・根拠の要約（読み取り専用）
- gate_undo          : 直近の Gate 書込み（shadow/teach/sleep）を巻き戻す

起動: sys1-gate mcp
"""

from __future__ import annotations

import json
import sys
from typing import Any, Dict, List, Optional

from .ops import (
    build_request_from_dict,
    evaluate_request,
    load_bundle,
    teach,
    trust_report,
    undo,
)

MCP_PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "systemone-gate", "version": "0.7.0"}

TOOLS_SCHEMA: List[Dict[str, Any]] = [
    {
        "name": "gate_evaluate",
        "description": (
            "Purpose: evaluate one approval-gate request with the calibrated multimodal gatekeeper and return "
            "a GateDecision, friendly ux_summary, caller_handoff, and Trust Certificate (APPROVE/REJECT/DEFER). "
            "Inputs: bundle_path (validated p4-bundle JSON path), request object (case_id, text, optional "
            "attachments paths, evidence_ids, scope, sensitivity, privacy_mode, metadata), optional answers "
            "object for deterministic offline replay, optional live (default false; set true to call the "
            "configured System 1 decider from .env), and optional escalation_mode ('caller' default to hand "
            "ambiguous/OOD cases back to a caller VLM without double-VLM billing, 'internal' for GATE_SYSTEM2_*, "
            "or 'none'). "
            "Outputs: JSON object with action, ux_badge, ux_summary, caller_handoff, route_layer, score, "
            "threshold, reasons, and certificate. "
            "Constraints: read-only on disk; offline deterministic unless live=true; missing answers with "
            "live=false, unsupported media modalities, or cloud deciders in strict_privacy mode all fail closed "
            "to DEFER; no API keys or secrets are emitted. "
            "Errors: invalid bundle/hash raises BundleValidationError; unknown privacy_mode, escalation_mode, "
            "or malformed request raises ValueError/GateOpsError with a short message. "
            "Example: {\"bundle_path\":\"bundle.json\",\"request\":{\"case_id\":\"c1\",\"text\":\"...\","
            "\"evidence_ids\":[\"ev_1\"]},\"live\":true,\"escalation_mode\":\"caller\"}."
        ),
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "bundle_path": {"type": "string", "description": "Path to a validated schema p4-bundle-1.0 JSON file."},
                "request": {
                    "type": "object",
                    "description": "GateRequest fields: case_id (required), text, attachments, evidence_ids, scope, sensitivity, privacy_mode, metadata.",
                    "properties": {
                        "case_id": {"type": "string"},
                        "text": {"type": "string"},
                        "attachments": {"type": "array", "items": {"type": "object"}},
                        "evidence_ids": {"type": "array", "items": {"type": "string"}},
                        "scope": {"type": "object"},
                        "sensitivity": {"type": "string", "default": "internal"},
                        "privacy_mode": {"type": "string", "enum": ["standard", "strict_privacy", "local_only"], "default": "standard"},
                        "metadata": {"type": "object"},
                    },
                    "required": ["case_id"],
                },
                "answers": {"type": "object", "description": "Optional static oracle answers by stage (L1.5/L2) for offline replay."},
                "live": {
                    "type": "boolean",
                    "description": "Set true to invoke the configured System 1 decider from .env (default false = offline deterministic).",
                    "default": False,
                },
                "escalation_mode": {
                    "type": "string",
                    "enum": ["caller", "internal", "none"],
                    "description": "Live Layer 2 escalation policy: 'caller' (default; hands off to caller VLM/human), 'internal' (GATE_SYSTEM2_* VLM), or 'none'.",
                    "default": "caller",
                },
            },
            "required": ["bundle_path", "request"],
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
            "Outputs: dry_run=true returns a preview without writing; dry_run=false returns applied manifest summary "
            "and an undo hint; existing entry IDs are not overwritten. "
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
                "topic": {"type": "string", "default": ""},
                "sensitivity": {"type": "string", "default": "internal"},
                "valid_from": {"type": "string", "description": "ISO8601 valid-from timestamp (optional)."},
                "supersedes": {"type": "array", "items": {"type": "string"}, "default": []},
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
            "Outputs: JSON summary with bundle_id, bundle_hash, conformal, maturity, checks and provider routing names. "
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
            "Purpose: revert the most recent gatekeeper write: a shadow log append (via .sys1_gate_undo.json) or "
            "the latest memory-store manifest application (via the memory store undo journal). "
            "Inputs: store_dir (directory holding shadow_log.jsonl and/or the FileMemoryStore). "
            "Outputs: JSON with restored count and operation kind; returns restored=0 when nothing can be undone. "
            "Constraints: does not recover physical deletions; read-only when no journal entry exists; no network. "
            "Errors: invalid store directory or malformed journal raises GateOpsError/OSError. "
            "Example: {\"store_dir\":\"store\"}."
        ),
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {"store_dir": {"type": "string", "description": "Directory containing gate journals/memory store."}},
            "required": ["store_dir"],
        },
    },
]


def execute_tool(name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
    """MCP ツールを実行して構造化結果を返す。"""
    if name == "gate_evaluate":
        bundle = load_bundle(str(arguments["bundle_path"]))
        req = build_request_from_dict(arguments.get("request") or {})
        answers = arguments.get("answers") if isinstance(arguments.get("answers"), dict) else None
        live = bool(arguments.get("live", False))
        esc_raw = str(arguments.get("escalation_mode", "caller")).strip().lower()
        if esc_raw not in ("caller", "internal", "none"):
            raise ValueError(f"Unsupported escalation_mode={esc_raw!r}. Use caller, internal, or none.")
        return evaluate_request(
            bundle,
            req,
            answers,
            live=live,
            escalation_mode=esc_raw,  # type: ignore[arg-type]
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


def handle_jsonrpc_message(message: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """JSON-RPC メッセージを処理する（通知は None）。"""
    method = message.get("method")
    msg_id = message.get("id")
    if method == "initialize":
        return {
            "jsonrpc": "2.0", "id": msg_id,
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
            content = execute_tool(str(params.get("name")), params.get("arguments") or {})
            return {
                "jsonrpc": "2.0", "id": msg_id,
                "result": {"content": [{"type": "text", "text": json.dumps(content, ensure_ascii=False)}]},
            }
        except Exception as exc:  # noqa: BLE001
            return {"jsonrpc": "2.0", "id": msg_id,
                    "error": {"code": -32603, "message": f"{type(exc).__name__}: {exc}"}}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {}}
    return {"jsonrpc": "2.0", "id": msg_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"}}


def run_stdio_server() -> int:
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
        response = handle_jsonrpc_message(message)
        if response is not None:
            sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            sys.stdout.flush()
    return 0
