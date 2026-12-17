# -*- coding: utf-8 -*-
"""systemone-memory の MCP stdio サーバー（4 ツール、TDQS 6 次元準拠、v0.8.0）。

- curate_memory   : 記憶ディレクトリを整理し、監査可能なマニフェストを返す（dry_run 既定、dry_run=false でストア適用）
- memory_manifest : 保存済みマニフェスト JSON を検証・集計する
- undo_memory     : 直近のマニフェスト適用を巻き戻す（物理削除は対象外）
- purge_memory    : derived_from DAG ごと物理削除する（既定 dry_run=true、実行は復元不能）

起動: sys1 mcp --profiles all（推奨）または sys1-memory mcp
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from .curate import DEFAULT_POLICY, INCLUDE_MEDIA_MODES, TEMPORAL_MODES, curate_memory
from .loaders import load_directory_entries
from .store import FileMemoryStore, purge

MCP_PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "systemone-memory", "version": "0.8.0"}

TOOLS_SCHEMA: List[Dict[str, Any]] = [
    {
        "name": "curate_memory",
        "description": (
            "Purpose: curate an agent memory directory (text logs and optional v0.7+ screenshot/PDF frames) "
            "before retrieval by deduplicating, filtering noise and confidential records locally, grouping "
            "revisions, and marking the canonical latest version in an auditable manifest (keep/archive/exclude). "
            "Use curate_for_rag for corporate document folders instead. "
            "Inputs: directory (memory folder), optional policy, recursive (default true), max_files (default 200), "
            "store_dir (optional FileMemoryStore target), dry_run (default true; set false explicitly to apply "
            "to store_dir), temporal_mode ('metadata_only' for trusted append-only timestamps, 'prompt' default, "
            "'prompt_prior', or 'content_only' for disordered archives), temporal_prior_weight, and include_media "
            "('auto', 'true', or 'false' default). "
            "Outputs: JSON with ux_summary, dry_run, stats, manifest, reasons, and applied (only when store_dir "
            "is given and dry_run=false). "
            "Constraints: safe dry-run preview by default—never modifies source files and never mutates store_dir "
            "unless dry_run=false is set explicitly; applied manifest changes are reversible with undo_memory; "
            "keep a local-only decider for zero confidential egress. "
            "Errors: missing directory or invalid temporal_mode/include_media raises ValueError; stale store "
            "revision raises StaleRevisionError. "
            "Example: {\"directory\":\"./memory\",\"temporal_mode\":\"metadata_only\",\"include_media\":\"auto\","
            "\"store_dir\":\"./memory_store\",\"dry_run\":true}."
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
                    "description": "Optional memory store directory. Mutated ONLY when dry_run=false.",
                },
                "dry_run": {
                    "type": "boolean",
                    "description": "If true (default), preview only without mutating store_dir. Set false to apply.",
                    "default": True,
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
                "include_media": {
                    "type": "string",
                    "enum": list(INCLUDE_MEDIA_MODES),
                    "description": (
                        "Media attachment mode: auto (attach only on a multimodal decider), "
                        "true (force attach), false (text only; default)."
                    ),
                    "default": "false",
                },
            },
            "required": ["directory"],
        },
    },
    {
        "name": "memory_manifest",
        "description": (
            "Purpose: validate and summarize a saved curation manifest JSON before applying it to a memory store. "
            "Inputs: path (file path to manifest JSON). "
            "Outputs: JSON with revision, per-action counts (keep/archive/exclude/quarantine), total, and ux_summary. "
            "Constraints: read-only, deterministic, no network calls, no side effects. "
            "Errors: missing file raises FileNotFoundError; malformed JSON raises JSONDecodeError. "
            "Example: {\"path\":\"./manifest.json\"}."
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
            "Purpose: revert the most recent curate_memory manifest application in a FileMemoryStore, restoring "
            "previous keep/archive/exclude statuses from its undo journal. Use undo_triage for file moves and "
            "gate_undo for gatekeeper shadow/bundle/teach writes. "
            "Inputs: store_dir (FileMemoryStore directory). "
            "Outputs: JSON with restored count, revision info, and ux_summary. "
            "Constraints: mutates store manifest; CANNOT recover irreversible physical deletions made by purge_memory. "
            "Errors: invalid store directory or corrupt journal raises OSError/ValueError. "
            "Example: {\"store_dir\":\"./memory_store\"}."
        ),
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {"store_dir": {"type": "string", "description": "Memory store directory."}},
            "required": ["store_dir"],
        },
    },
    {
        "name": "purge_memory",
        "description": (
            "Purpose: physically purge a sensitive memory entry and ALL of its derived_from DAG descendants "
            "(summaries, extracted facts, audit caches) from a file-backed memory store. "
            "Inputs: store_dir (FileMemoryStore directory), entry_id (root entry ID to purge), and dry_run "
            "(default true for plan preview; set false explicitly only after user confirms). "
            "Outputs: JSON with dry_run, found, would_delete/deleted counts, descendant_ids, remaining_descendants, "
            "warning, and ux_summary. "
            "Constraints: default dry_run=true changes nothing; dry_run=false is IRREVERSIBLE physical deletion "
            "cascading through derived_from and CANNOT be undone with undo_memory. "
            "Errors: invalid store_dir raises OSError; unknown entry_id returns found=false safely. "
            "Example: {\"store_dir\":\"./memory_store\",\"entry_id\":\"screenshot_001\",\"dry_run\":true}."
        ),
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": True,
            "idempotentHint": True,
            "openWorldHint": False,
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "store_dir": {"type": "string", "description": "Memory store directory."},
                "entry_id": {"type": "string", "description": "Root entry ID to purge."},
                "dry_run": {
                    "type": "boolean",
                    "description": "If true (default), only plan; set false to execute irreversible physical deletion.",
                    "default": True,
                },
            },
            "required": ["store_dir", "entry_id"],
        },
    },
]


def _resolve_cfg(cfg: Optional[Any] = None) -> Any:
    if cfg is not None:
        return cfg
    from systemone_pathfinder.config import load_config

    return load_config(Path.cwd())


def _client(cfg: Optional[Any] = None) -> Any:
    from systemone_pathfinder.providers import create_client

    return create_client(_resolve_cfg(cfg))


def _capabilities(cfg: Optional[Any] = None) -> Any:
    """現在の設定からデシジョンモデル能力プロファイルを推論する（失敗時は None）。"""
    try:
        from systemone_pathfinder.capabilities import infer_model_capabilities

        resolved = _resolve_cfg(cfg)
        return infer_model_capabilities(resolved.provider, resolved.model, resolved.endpoint)
    except Exception:  # noqa: BLE001
        return None


def execute_tool(name: str, arguments: Dict[str, Any], cfg: Optional[Any] = None) -> Dict[str, Any]:
    """ツールを実行して構造化結果を返す。``cfg`` 指定時はそのプロバイダ設定を引き継ぐ。"""
    if name == "curate_memory":
        directory = Path(str(arguments["directory"])).resolve()
        if not directory.is_dir():
            raise ValueError(f"Directory not found: {directory}")
        caps = _capabilities(cfg)
        include_media = str(arguments.get("include_media", "false"))
        dry_run = bool(arguments.get("dry_run", True))
        loader_report: Dict[str, int] = {}
        entries = load_directory_entries(
            directory,
            recursive=bool(arguments.get("recursive", True)),
            max_files=int(arguments.get("max_files", 200)),
            include_media=include_media,
            capabilities=caps,
            report=loader_report,
        )
        if not entries:
            return {
                "dry_run": True,
                "ux_summary": f"記憶の対象ファイルが見つかりませんでした: {directory}",
                "manifest": [],
            }
        res = curate_memory(
            _client(cfg),
            entries,
            policy=str(arguments.get("policy", DEFAULT_POLICY)),
            stage3_temporal_mode=str(arguments.get("temporal_mode", "prompt")),
            temporal_prior_weight=float(arguments.get("temporal_prior_weight", 1.0)),
            include_media=include_media,
            capabilities=caps,
        )
        res.stats.update(
            {
                "loader_media_loaded": loader_report.get("media_loaded", 0),
                "loader_skipped_media": loader_report.get("skipped_media", 0),
                "loader_skipped_low_resolution": loader_report.get("skipped_low_resolution", 0),
            }
        )
        store_dir = arguments.get("store_dir")
        payload: Dict[str, Any] = {
            "dry_run": True if (not store_dir or dry_run) else False,
            "stats": res.stats,
            "manifest": res.manifest.to_dict(),
            "reasons": res.reasons,
        }
        base_summary = (
            f"記憶 {res.stats['total_input']} 件を点検 → 採用 {res.stats['kept']} 件"
            f"（アーカイブ {res.stats['archived']} / 除外 {res.stats['excluded']}）。元ファイルは変更していません。"
        )
        if store_dir:
            store_path = Path(str(store_dir))
            if dry_run:
                payload["would_apply_to_store"] = store_path.name
                payload["ux_summary"] = (
                    f"📝 {base_summary}（プレビューのみ: ストア {store_path.name} にはまだ適用していません）"
                )
                payload["next_step_hint"] = (
                    "内容をユーザーへ提示し、承認されたら dry_run=false を指定してストアへ適用してください"
                    "（適用後も undo_memory で巻き戻せます）。"
                )
            else:
                store = FileMemoryStore(store_path)
                existing = {e.id for e in store.list_entries(include_inactive=True)}
                for e in entries:
                    if e.id not in existing:
                        store.put(e)
                current = json.loads((store_path / "manifest.json").read_text(encoding="utf-8"))
                res.manifest.revision = int(current["revision"])
                payload["applied"] = store.apply(res.manifest)
                payload["ux_summary"] = (
                    f"✅ {base_summary}ストア {store_path.name} へ適用しました（undo_memory で巻き戻し可能）。"
                )
                payload["undo_hint"] = f"undo_memory(store_dir='{store_path}') で直前の適用を戻せます。"
        else:
            payload["ux_summary"] = f"📝 {base_summary}"
            payload["next_step_hint"] = (
                "ストアへ反映したい場合は store_dir と dry_run=false を指定して再実行してください。"
            )
        return payload

    if name == "memory_manifest":
        raw = json.loads(Path(str(arguments["path"])).read_text(encoding="utf-8"))
        data = raw.get("manifest", raw)
        counts: Dict[str, int] = {}
        for d in data.get("decisions", []):
            counts[d["action"]] = counts.get(d["action"], 0) + 1
        total = sum(counts.values())
        summary_parts = ", ".join(f"{k}: {v}" for k, v in sorted(counts.items())) or "なし"
        return {
            "revision": data.get("revision"),
            "actions": counts,
            "total": total,
            "ux_summary": f"📋 マニフェスト集計（revision={data.get('revision')} / 合計 {total} 件: {summary_parts}）。",
        }

    if name == "undo_memory":
        store = FileMemoryStore(Path(str(arguments["store_dir"])))
        res_undo = dict(store.undo_last_apply())
        restored = int(res_undo.get("restored", 0))
        res_undo["ux_summary"] = (
            f"↩️ 直近の記憶マニフェスト適用を巻き戻しました（復元: {restored} 件）。"
            if restored > 0
            else "ℹ️ 巻き戻し可能な記憶マニフェスト適用履歴がありませんでした。"
        )
        return res_undo

    if name == "purge_memory":
        store = FileMemoryStore(Path(str(arguments["store_dir"])))
        entry_id = str(arguments["entry_id"])
        is_dry = bool(arguments.get("dry_run", True))
        res_purge = dict(purge(store, entry_id, dry_run=is_dry))
        desc_n = len(res_purge.get("descendant_ids") or [])
        if not res_purge.get("found"):
            res_purge["ux_summary"] = f"ℹ️ 対象エントリ '{entry_id}' は記憶ストアに見つかりませんでした。"
        elif is_dry:
            res_purge["ux_summary"] = (
                f"⚠️ 完全削除プレビュー（まだ削除していません）: '{entry_id}' と派生ノード {desc_n} 件"
                f"（計 {res_purge.get('would_delete', 0)} 件）を削除予定です。実行すると復元不能です。"
            )
            res_purge["next_step_hint"] = (
                "対象と派生ノード一覧をユーザーへ提示し、復元不能であることを確認したうえで dry_run=false で実行してください。"
            )
        else:
            res_purge["ux_summary"] = (
                f"🗑️ '{entry_id}' と派生ノード {desc_n} 件（計 {res_purge.get('deleted', 0)} 件）を"
                "物理削除しました（復元不能・残留派生 0 件）。"
            )
        return res_purge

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
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}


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
