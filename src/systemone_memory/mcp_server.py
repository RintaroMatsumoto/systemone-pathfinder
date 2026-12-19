# -*- coding: utf-8 -*-
"""systemone-memory の MCP stdio サーバー（5 ツール、TDQS 6 次元準拠、v0.10.0）。

- curate_memory    : 記憶ディレクトリを条件対応で整理し、監査可能なマニフェストを返す（dry_run 既定）
- memory_calibrate : 確認済みラベルから校正 JSON を生成・検証（または確認シート出力、dry_run 既定）
- memory_manifest  : 保存済みマニフェスト JSON を検証・集計する
- undo_memory      : 直近のマニフェスト適用を巻き戻す（物理削除は対象外）
- purge_memory     : derived_from DAG ごと物理削除する（既定 dry_run=true、実行は復元不能）

起動: sys1 mcp --profiles all（推奨）または sys1-memory mcp
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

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
from .curate import (
    DEFAULT_POLICY,
    INCLUDE_MEDIA_MODES,
    TEMPORAL_MODES,
    curation_category_counts,
    curate_memory,
    format_memory_curation_ux,
)
from .escalation import create_escalator_from_env, read_strict_privacy_env
from .loaders import load_directory_entries
from .store import FileMemoryStore, purge

MCP_PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "systemone-memory", "version": "0.10.0"}

TOOLS_SCHEMA: List[Dict[str, Any]] = [
    {
        "name": "curate_memory",
        "description": (
            "Purpose: curate an agent memory directory (text logs and optional PNG/PDF frames) by deduplicating, "
            "filtering noise/confidential items locally, and distinguishing true revisions from conditional coexistence "
            "and temporary overrides via System 1 relation probes plus asymmetric Conformal Selective Archiving "
            "(safety floor max_archive_risk=0.50; L0 fails closed to hold_review when uncalibrated). v0.10 default "
            "conditional_v010 isolates Stage 2 filtering from old/new revision decisions and supports optional "
            "Hybrid Conformal Escalation to a System 2 client (keep_only: clear review only with zero new archives; "
            "full_archive_calibrated: E2E single recalibration; full_archive_alpha_split: research alpha-split). "
            "Use memory_calibrate to build a calibration JSON from reviewed labels, and curate_for_rag for corporate docs. "
            "Inputs: directory, optional policy (auto-selects mode default), recursive, max_files, store_dir, dry_run "
            "(default true), temporal_mode, temporal_prior_weight, include_media ('auto'|'true'|'false'), "
            "curation_policy_mode (default 'conditional_v010' | 'conditional_v090' | 'legacy_v080'), stage2_batch_policy "
            "('topic_disjoint' default for v010 | 'single_document' | 'legacy_contiguous'), escalation_mode "
            "('none' default | 'keep_only' | 'full_archive_calibrated' | 'full_archive_alpha_split'), strict_privacy "
            "(default false; blocks non-local S2 with fail-closed hold), conformal_alpha (default 0.05), max_archive_risk "
            "(default 0.50), calibration_path, cluster_linkage ('complete' default), and relation_probe_symmetric. "
            "Outputs: JSON with plain-language 4-category ux_summary, dry_run, stats (conformal/relation_counts/"
            "hold_review/escalation_calls), manifest with escalation audit metadata, reasons, next_step_hint, and "
            "applied (only when store_dir is set and dry_run=false). "
            "Constraints: dry_run=true by default; never mutates source files; reversible with undo_memory; uncalibrated "
            "L0 or scope/hash mismatch produces zero auto-archives; confidential items are never sent to cloud S2. "
            "Errors: missing directory, invalid parameters, missing escalator config, or malformed calibration file "
            "raises ValueError; stale store revision raises StaleRevisionError. "
            "Example: {\"directory\":\"./memory\",\"curation_policy_mode\":\"conditional_v010\","
            "\"escalation_mode\":\"none\",\"conformal_alpha\":0.05,\"max_archive_risk\":0.5,\"dry_run\":true}."
        ),
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "directory": {"type": "string", "description": "Directory containing memory files."},
                "policy": {
                    "type": "string",
                    "description": (
                        "Optional custom keep/reject policy. Omit to auto-select DEFAULT_POLICY_V090 in "
                        "conditional_v090 mode (keeps temporary business exceptions) or legacy policy in legacy_v080."
                    ),
                },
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
                        "v0.10.0 conditional_v010 (default) purifies Stage 2 (keeps old and new business records) "
                        "with topic-disjoint batching; conditional_v090 reproduces v0.9 Stage 2 for regression; "
                        "legacy_v080 reproduces v0.8.0."
                    ),
                    "default": DEFAULT_CURATION_POLICY_MODE,
                },
                "stage2_batch_policy": {
                    "type": "string",
                    "enum": list(STAGE2_BATCH_POLICIES),
                    "description": (
                        "Stage 2 batch schedule for conditional_v010: topic_disjoint (default; never co-batches "
                        "same-topic docs; untagged normal text uses anchor-disjoint packing), single_document "
                        "(research ablation), or legacy_contiguous (v0.9 reproduction; default for old modes)."
                    ),
                },
                "escalation_mode": {
                    "type": "string",
                    "enum": list(ESCALATION_MODES),
                    "description": (
                        "Optional System 2 escalation (default none): keep_only clears review on held items with "
                        "zero new archives and reuses S1 calibration; full_archive_calibrated uses E2E single "
                        "recalibration (requires hybrid_e2e_single calibration); full_archive_alpha_split is a "
                        "research alpha-split control (requires hybrid_alpha_split calibration)."
                    ),
                    "default": "none",
                },
                "strict_privacy": {
                    "type": "boolean",
                    "description": (
                        "If true, never call a non-local System 2 escalator; held items stay keep+needs_review "
                        "(fail-closed). Confidential items are never sent to cloud S2 even when false."
                    ),
                    "default": False,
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
        "name": "memory_calibrate",
        "description": (
            "Purpose: build and validate a local calibration JSON (schema_version='2' with calibration_scope and "
            "auto-stamped scoring_spec_hash) for curate_memory from human-reviewed labels, or export a blank review-label "
            "sheet from an L0 curate_memory manifest. Use gate_calibrate for approval gate bundles instead. "
            "Inputs: optional manifest_path (saved curate_memory output), calibration_scope ('s1_single' | "
            "'hybrid_e2e_single' | 'hybrid_alpha_split'; omit to infer from manifest), labels/labels_path "
            "([{id, still_valid}]), records/records_path ([{id, risk_score, still_valid}]), alpha (default 0.05), "
            "alpha_s1/alpha_s2 and split_seed (hybrid_alpha_split research control), max_archive_risk (default 0.50 "
            "safety floor), export_template (true to return/save a blank review sheet), out_path (written only when "
            "dry_run=false), and dry_run (default true). "
            "Outputs: JSON with dry_run, written, calibrated, calibration_scope, escalation_mode, n_cal, n_min_required, "
            "samples_needed, effective_threshold_lambda, threshold_lambda_s1/s2, branch2_disabled, scoring_spec_hash, "
            "ux_summary, and next_step_hint. "
            "Constraints: fail-closed when n_cal < n_min(alpha) or threshold is inadmissible (writes nothing); "
            "hybrid_alpha_split is a research alpha-split control and fails closed if Cal_2 held samples are insufficient; "
            "dry_run=true by default; no network calls. "
            "Errors: missing input files, out-of-range alpha/scores, missing split metadata, or missing out_path when "
            "dry_run=false raises ValueError. "
            "Example: {\"manifest_path\":\"./manifest.json\",\"labels_path\":\"./review_labels.json\","
            "\"out_path\":\"./memory_calibration.json\",\"dry_run\":true}."
        ),
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "manifest_path": {"type": "string", "description": "Path to a saved curate_memory manifest JSON."},
                "labels": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": "Reviewed labels [{id, still_valid}] matched against manifest_path supersession_score.",
                },
                "labels_path": {"type": "string", "description": "Path to JSON/JSONL file of reviewed labels [{id, still_valid}]."},
                "records": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": "Direct scored calibration records [{id, risk_score, still_valid}].",
                },
                "records_path": {"type": "string", "description": "Path to JSON/JSONL file of scored calibration records."},
                "alpha": {"type": "number", "description": "Target marginal FAR upper bound alpha in (0,1); default 0.05.", "default": 0.05},
                "alpha_s1": {
                    "type": "number",
                    "description": "hybrid_alpha_split research control: S1 branch alpha (default alpha/2; must satisfy alpha_s1+alpha_s2<=alpha).",
                },
                "alpha_s2": {
                    "type": "number",
                    "description": "hybrid_alpha_split research control: S2 branch alpha (default alpha-alpha_s1).",
                },
                "split_seed": {
                    "type": "integer",
                    "description": "hybrid_alpha_split deterministic cluster-level Cal_1/Cal_2 split seed (default 0).",
                    "default": 0,
                },
                "calibration_scope": {
                    "type": "string",
                    "enum": list(CALIBRATION_SCOPES),
                    "description": (
                        "Calibration scope: s1_single (S1 calibration reusable by none/keep_only), hybrid_e2e_single "
                        "(full_archive_calibrated only), or hybrid_alpha_split (full_archive_alpha_split research "
                        "only). Omit to infer from the manifest."
                    ),
                },
                "max_archive_risk": {
                    "type": "number",
                    "description": "Monotone safety floor ceiling min(lambda, max_archive_risk) in [0,1]; default 0.50. For hybrid_alpha_split this is also the bound routing_floor.",
                    "default": DEFAULT_MAX_ARCHIVE_RISK,
                },
                "export_template": {
                    "type": "boolean",
                    "description": "If true, extract an unlabeled review sheet from manifest_path instead of fitting.",
                    "default": False,
                },
                "out_path": {"type": "string", "description": "Output JSON path written only when dry_run=false."},
                "dry_run": {
                    "type": "boolean",
                    "description": "If true (default), preview calibration without writing out_path.",
                    "default": True,
                },
            },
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
        mode = str(arguments.get("curation_policy_mode", DEFAULT_CURATION_POLICY_MODE))
        raw_policy = arguments.get("policy")
        if raw_policy is not None:
            policy_used = str(raw_policy)
        elif mode == "legacy_v080":
            policy_used = DEFAULT_POLICY
        elif mode == "conditional_v010":
            policy_used = DEFAULT_POLICY_V010
        else:
            policy_used = DEFAULT_POLICY_V090
        calibration_path = arguments.get("calibration_path")
        escalation_mode = str(arguments.get("escalation_mode", "none"))
        escalator = create_escalator_from_env() if escalation_mode != "none" else None
        strict_privacy = bool(arguments.get("strict_privacy", False)) or read_strict_privacy_env()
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
            escalation_mode=escalation_mode,
            stage3_escalator=escalator,
            strict_privacy=strict_privacy,
            stage2_batch_policy=arguments.get("stage2_batch_policy"),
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
            conf_st = res.stats.get("conformal") or {}
            if isinstance(conf_st, dict) and conf_st and not conf_st.get("calibrated"):
                gap = max(0, int(conf_st.get("n_min", 19) or 19) - int(conf_st.get("n_cal", 0) or 0))
                payload["next_step_hint"] = (
                    f"自動の旧版判定を有効にするには確認データがあと {gap} 件必要です。"
                    "memory_calibrate(manifest_path=..., export_template=true) で確認シートを作成し、"
                    "ラベル付け後に memory_calibrate で校正 JSON を生成できます。このまま L0 でストア保存する場合は store_dir と dry_run=false を指定してください。"
                )
            else:
                payload["next_step_hint"] = (
                    "ストアへ反映したい場合は store_dir と dry_run=false を指定して再実行してください。"
                )
        return payload

    if name == "memory_calibrate":
        is_dry = bool(arguments.get("dry_run", True))
        out_path = arguments.get("out_path")
        if bool(arguments.get("export_template", False)):
            mpath = arguments.get("manifest_path")
            if not mpath:
                raise ValueError("manifest_path is required when export_template=true")
            raw_manifest = json.loads(Path(str(mpath)).read_text(encoding="utf-8"))
            tpl = extract_review_template(raw_manifest)
            written_tpl = False
            if not is_dry:
                if not out_path:
                    raise ValueError("out_path is required when export_template=true and dry_run=false")
                target = Path(str(out_path)).resolve()
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(json.dumps(tpl, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                written_tpl = True
            return {
                "dry_run": is_dry,
                "written": written_tpl,
                "out_path": Path(str(out_path)).name if out_path else None,
                "template": tpl,
                "ux_summary": (
                    f"📝 確認用ラベル記入シートを作成しました（候補 {len(tpl['records'])} 件 / 必要 {tpl['n_min_required']} 件）。"
                    "各レコードの still_valid に true（残すべき）または false（古い版）を記入して memory_calibrate へ渡してください。"
                ),
                "next_step_hint": "記入したファイル（または records 配列）を memory_calibrate へ渡して校正プレビューを実行してください。",
            }
        decider_model = ""
        try:
            decider_model = client_model_name(_client(cfg))
        except Exception:  # noqa: BLE001
            decider_model = ""
        return calibrate_memory_gate(
            manifest_path=arguments.get("manifest_path"),
            labels=arguments.get("labels"),
            labels_path=arguments.get("labels_path"),
            records=arguments.get("records"),
            records_path=arguments.get("records_path"),
            alpha=float(arguments.get("alpha", 0.05)),
            max_archive_risk=float(arguments.get("max_archive_risk", DEFAULT_MAX_ARCHIVE_RISK)),
            decider_model=decider_model,
            out_path=out_path,
            apply=not is_dry,
            calibration_scope=arguments.get("calibration_scope"),
            alpha_s1=arguments.get("alpha_s1"),
            alpha_s2=arguments.get("alpha_s2"),
            split_seed=int(arguments.get("split_seed", 0) or 0),
        )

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
