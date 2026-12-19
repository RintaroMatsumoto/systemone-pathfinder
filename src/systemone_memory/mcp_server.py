# -*- coding: utf-8 -*-
"""systemone-memory の MCP stdio サーバー（4 ツール、TDQS 6 次元準拠、v0.9.0）。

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

from .conditional import (
    CLUSTER_LINKAGES,
    CURATION_POLICY_MODES,
    DEFAULT_MAX_ARCHIVE_RISK,
    DEFAULT_POLICY_V090,
)
from .curate import (
    DEFAULT_POLICY,
    INCLUDE_MEDIA_MODES,
    TEMPORAL_MODES,
    curation_category_counts,
    curate_memory,
    format_memory_curation_ux,
)
from .loaders import load_directory_entries
from .store import FileMemoryStore, purge

MCP_PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "systemone-memory", "version": "0.9.0"}

TOOLS_SCHEMA: List[Dict[str, Any]] = [
    {
        "name": "curate_memory",
        "description": (
            "Purpose: curate an agent memory directory (text logs and optional multimodal screenshot/PDF "
            "frames) before retrieval by deduplicating, filtering noise and confidential records locally, "
            "distinguishing true revisions from conditional coexistence and temporary overrides, and returning "
            "an auditable manifest. In v0.9.0 conditional_v090 mode the Stage 3 gate uses System 1 pair-relation "
            "probes plus asymmetric Conformal Selective Archiving (L0 fail-closed hold_review when calibration "
            "is absent/insufficient; calibrated archive only when risk <= conformal threshold). "
            "Use curate_for_rag for corporate document folders instead. "
            "Inputs: directory (memory folder), optional policy, recursive (default true), max_files (default 200), "
            "store_dir (optional FileMemoryStore target), dry_run (default true; set false explicitly to apply), "
            "temporal_mode ('metadata_only', 'prompt' default, 'prompt_prior', or 'content_only'), "
            "temporal_prior_weight, include_media ('auto', 'true', or 'false' default), curation_policy_mode "
            "('legacy_v080' or 'conditional_v090' default), conformal_alpha (default 0.05; target false-archive "
            "risk), calibration_path (optional local calibration JSON; omit => L0 fail-closed), cluster_linkage "
            "('complete' default, 'average', or 'legacy_single'), and relation_probe_symmetric (default true). "
            "Outputs: JSON with ux_summary (plain-language 4 categories: latest adopted / archived old version / "
            "conditional coexistence kept / held for review), dry_run, stats (including hold_review, relation_counts, "
            "conformal diagnostics), manifest, reasons, and applied (only when store_dir is given and dry_run=false). "
            "Constraints: safe dry-run preview by default—never modifies source files and never mutates store_dir "
            "unless dry_run=false is explicitly set; applied manifest changes are reversible with undo_memory; "
            "keep a local-only decider for zero confidential egress; in conditional_v090 an uncalibrated or "
            "insufficiently calibrated run cannot auto-archive (all candidates become keep + needs_review=true). "
            "Errors: missing directory, invalid temporal_mode/include_media/policy/linkage/alpha, or malformed/"
            "mismatched calibration file (missing file, invalid JSON/schema, alpha mismatch, invalid scores) raises "
            "ValueError; stale store revision raises StaleRevisionError; calibration hash mismatch or insufficient "
            "samples returns a fail-closed manifest with stats.conformal.calibrated=false rather than crashing. "
            "Example: {\"directory\":\"./memory\",\"curation_policy_mode\":\"conditional_v090\","
            "\"conformal_alpha\":0.05,\"calibration_path\":\"./calibration.json\","
            "\"temporal_mode\":\"metadata_only\",\"store_dir\":\"./memory_store\",\"dry_run\":true}."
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
                "curation_policy_mode": {
                    "type": "string",
                    "enum": list(CURATION_POLICY_MODES),
                    "description": (
                        "v0.9.0 conditional_v090 (default) uses the duration-unbiased Stage 2 policy, "
                        "complete-linkage + anchor-guarded clustering, relation probes, and conformal "
                        "selective archiving. legacy_v080 reproduces v0.8.0 behavior for baselines/regression."
                    ),
                    "default": "conditional_v090",
                },
                "conformal_alpha": {
                    "type": "number",
                    "description": (
                        "Target per-candidate false-archive rate alpha in (0,1) for asymmetric conformal "
                        "selective archiving; default 0.05 requires n_min(0.05)=19 calibration records."
                    ),
                    "default": 0.05,
                    "exclusiveMinimum": 0,
                    "exclusiveMaximum": 1,
                },
                "calibration_path": {
                    "type": "string",
                    "description": (
                        "Optional local calibration JSON path (schema_version='1', alpha, matching "
                        "scoring_spec_hash, records [{id, risk_score, still_valid}]). Omit for L0 fail-closed "
                        "(no automatic archive; held for review)."
                    ),
                },
                "cluster_linkage": {
                    "type": "string",
                    "enum": list(CLUSTER_LINKAGES),
                    "description": (
                        "Candidate clustering linkage: complete (default; clique merges, no single-link chains), "
                        "average, or legacy_single (v0.8.0 Union-Find ablation). All modes use anchor_guard."
                    ),
                    "default": "complete",
                },
                "relation_probe_symmetric": {
                    "type": "boolean",
                    "description": (
                        "If true (default), query each pair in both A/B orders and average the normalized "
                        "relation probabilities to cancel position bias. Set false only for ablations."
                    ),
                    "default": True,
                },
                "max_archive_risk": {
                    "type": "number",
                    "description": (
                        "Safety floor ceiling on effective archive risk threshold min(lambda, max_archive_risk) "
                        "in [0,1]; default 0.50 prevents auto-archiving below 50% supersession probability even "
                        "if raw conformal lambda is loose, while preserving the finite-sample FAR <= alpha bound."
                    ),
                    "default": DEFAULT_MAX_ARCHIVE_RISK,
                    "minimum": 0,
                    "maximum": 1,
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
        mode = str(arguments.get("curation_policy_mode", "conditional_v090"))
        raw_policy = arguments.get("policy")
        policy_used = (
            str(raw_policy)
            if raw_policy is not None
            else (DEFAULT_POLICY if mode == "legacy_v080" else DEFAULT_POLICY_V090)
        )
        calibration_path = arguments.get("calibration_path")
        res = curate_memory(
            _client(cfg),
            entries,
            policy=policy_used,
            stage3_temporal_mode=str(arguments.get("temporal_mode", "prompt")),
            temporal_prior_weight=float(arguments.get("temporal_prior_weight", 1.0)),
            include_media=include_media,
            capabilities=caps,
            curation_policy_mode=mode,
            conformal_alpha=float(arguments.get("conformal_alpha", 0.05)),
            calibration_path=str(calibration_path) if calibration_path else None,
            cluster_linkage=str(arguments.get("cluster_linkage", "complete")),
            relation_probe_symmetric=bool(arguments.get("relation_probe_symmetric", True)),
            max_archive_risk=float(arguments.get("max_archive_risk", DEFAULT_MAX_ARCHIVE_RISK)),
        )
        res.stats.update(
            {
                "loader_media_loaded": loader_report.get("media_loaded", 0),
                "loader_skipped_media": loader_report.get("skipped_media", 0),
                "loader_skipped_low_resolution": loader_report.get("skipped_low_resolution", 0),
            }
        )
        ux_core = format_memory_curation_ux(res.manifest.decisions, res.stats)
        store_dir = arguments.get("store_dir")
        payload: Dict[str, Any] = {
            "dry_run": True if (not store_dir or dry_run) else False,
            "stats": res.stats,
            "manifest": res.manifest.to_dict(),
            "reasons": res.reasons,
            "ux_categories": curation_category_counts(res.manifest.decisions),
        }
        if store_dir:
            store_path = Path(str(store_dir))
            if dry_run:
                payload["would_apply_to_store"] = store_path.name
                payload["ux_summary"] = (
                    f"📝 プレビューのみ（ストア {store_path.name} にはまだ適用していません）\n{ux_core}"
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
                    f"✅ ストア {store_path.name} へ適用しました（undo_memory で巻き戻し可能）。\n{ux_core}"
                )
                payload["undo_hint"] = f"undo_memory(store_dir='{store_path}') で直前の適用を戻せます。"
        else:
            payload["ux_summary"] = ux_core
            payload["next_step_hint"] = (
                "ストアへ反映したい場合は store_dir と dry_run=false を指定して再実行してください。"
            )
        return payload

    if name == "memory_manifest":
        raw = json.loads(Path(str(arguments["path"])).read_text(encoding="utf-8"))
        data = raw.get("manifest", raw)
        counts: Dict[str, int] = {}
        decisions = data.get("decisions", []) or []
        for d in decisions:
            counts[d["action"]] = counts.get(d["action"], 0) + 1
        total = sum(counts.values())
        categories = curation_category_counts(decisions)
        summary_parts = ", ".join(f"{k}: {v}" for k, v in sorted(counts.items())) or "なし"
        return {
            "revision": data.get("revision"),
            "actions": counts,
            "ux_categories": categories,
            "hold_review": categories["hold_review"],
            "total": total,
            "ux_summary": (
                f"📋 マニフェスト集計（revision={data.get('revision')} / 合計 {total} 件: {summary_parts}）。\n"
                f"  ✅ 最新版として採用: {categories['latest_keep']} 件\n"
                f"  🗄️ 旧版としてアーカイブ: {categories['archived']} 件\n"
                f"  🤝 条件が違うため両方保持: {categories['conditional_keep']} 件\n"
                f"  ⚠️ 安全側で保留（要確認）: {categories['hold_review']} 件"
            ),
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
