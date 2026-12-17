# -*- coding: utf-8 -*-
"""systemone-memory の MCP stdio サーバー（3 ツール）。

- curate_memory   : 記憶ディレクトリを整理し、監査可能なマニフェストを返す（任意でストアへ適用）
- memory_manifest : 保存済みマニフェスト JSON を検証・集計する
- undo_memory     : 直近のマニフェスト適用を巻き戻す（物理削除は対象外）

起動: sys1-memory mcp
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from .curate import DEFAULT_POLICY, TEMPORAL_MODES, curate_memory
from .loaders import load_directory_entries
from .store import FileMemoryStore

MCP_PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "systemone-memory", "version": "0.6.0"}

TOOLS_SCHEMA: List[Dict[str, Any]] = [
    {
        "name": "curate_memory",
        "description": (
            "Curate a memory directory before it is used for retrieval: dedupe, filter noise and "
            "confidential records (locally), group revisions, keep the canonical latest version, and "
            "return an auditable manifest (keep / archive / exclude). READ-ONLY on source files unless "
            "store_dir is given, in which case the manifest is applied to that memory store "
            "(reversible with undo_memory). Use it for memory hygiene; use the pathfinder server's "
            "curate_for_rag for document corpora."
        ),
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "directory": {"type": "string", "description": "Directory containing memory files."},
                "policy": {"type": "string", "description": "Optional keep/reject policy.", "default": DEFAULT_POLICY},
                "recursive": {"type": "boolean", "description": "Include subdirectories.", "default": True},
                "max_files": {"type": "integer", "description": "Maximum files to curate.", "default": 200},
                "store_dir": {
                    "type": "string",
                    "description": "Optional memory store directory to apply the manifest to.",
                },
                "temporal_mode": {
                    "type": "string",
                    "enum": list(TEMPORAL_MODES),
                    "description": "How Stage 3 uses valid_from timestamps and arrival order.",
                    "default": "prompt",
                },
                "temporal_prior_weight": {
                    "type": "number",
                    "description": "Log-odds temporal prior weight when temporal_mode='prompt_prior'.",
                    "default": 1.0,
                },
            },
            "required": ["directory"],
        },
    },
    {
        "name": "memory_manifest",
        "description": (
            "Validate and summarize a saved curation manifest JSON: counts per action "
            "(keep / archive / exclude / quarantine), target revision and total decisions. "
            "READ-ONLY. Use it to review a manifest before applying it with curate_memory(store_dir=...)."
        ),
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {"path": {"type": "string", "description": "Path to the manifest JSON file."}},
            "required": ["path"],
        },
    },
    {
        "name": "undo_memory",
        "description": (
            "Revert the most recent manifest application in a memory store "
            "(statuses restored from the undo journal). MUTATES the store's manifest. "
            "Physical deletions are NOT recoverable - this only reverts keep/archive/exclude changes."
        ),
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {"store_dir": {"type": "string", "description": "Memory store directory."}},
            "required": ["store_dir"],
        },
    },
]


def _client():
    from systemone_pathfinder.config import load_config
    from systemone_pathfinder.providers import create_client

    return create_client(load_config(Path.cwd()))


def execute_tool(name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
    """ツールを実行して構造化結果を返す。"""
    if name == "curate_memory":
        directory = Path(str(arguments["directory"])).resolve()
        if not directory.is_dir():
            raise ValueError(f"Directory not found: {directory}")
        entries = load_directory_entries(
            directory,
            recursive=bool(arguments.get("recursive", True)),
            max_files=int(arguments.get("max_files", 200)),
        )
        if not entries:
            return {"ux_summary": f"記憶の対象ファイルが見つかりませんでした: {directory}", "manifest": []}
        res = curate_memory(
            _client(),
            entries,
            policy=str(arguments.get("policy", DEFAULT_POLICY)),
            stage3_temporal_mode=str(arguments.get("temporal_mode", "prompt")),
            temporal_prior_weight=float(arguments.get("temporal_prior_weight", 1.0)),
        )
        payload: Dict[str, Any] = {
            "ux_summary": (
                f"記憶 {res.stats['total_input']} 件を点検 → 採用 {res.stats['kept']} 件"
                f"（アーカイブ {res.stats['archived']} / 除外 {res.stats['excluded']}）。元ファイルは変更していません。"
            ),
            "stats": res.stats,
            "manifest": res.manifest.to_dict(),
            "reasons": res.reasons,
        }
        store_dir = arguments.get("store_dir")
        if store_dir:
            store = FileMemoryStore(Path(str(store_dir)))
            existing = {e.id for e in store.list_entries(include_inactive=True)}
            for e in entries:
                if e.id not in existing:
                    store.put(e)
            current = json.loads((Path(str(store_dir)) / "manifest.json").read_text(encoding="utf-8"))
            res.manifest.revision = int(current["revision"])
            payload["applied"] = store.apply(res.manifest)
        return payload
    if name == "memory_manifest":
        raw = json.loads(Path(str(arguments["path"])).read_text(encoding="utf-8"))
        data = raw.get("manifest", raw)
        counts: Dict[str, int] = {}
        for d in data.get("decisions", []):
            counts[d["action"]] = counts.get(d["action"], 0) + 1
        return {"revision": data.get("revision"), "actions": counts, "total": sum(counts.values())}
    if name == "undo_memory":
        store = FileMemoryStore(Path(str(arguments["store_dir"])))
        return store.undo_last_apply()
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
            return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32603, "message": f"{type(exc).__name__}: {exc}"}}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {}}
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}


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
