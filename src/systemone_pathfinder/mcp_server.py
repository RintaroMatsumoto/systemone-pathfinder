"""外部依存ゼロの組み込み MCP (Model Context Protocol) stdio サーバー（v0.9.0、TDQS 6 次元準拠）。

Claude Code / Cursor / OpenCode / Antigravity 等の MCP クライアントから
`sys1-find mcp` として起動し、以下の 9 ツールを JSON-RPC 2.0 (stdio) で提供する
（全ドメイン統合サーバーは `sys1 mcp` を推奨）：

[検索・診断ツール (v0.2 互換)]
- search_tree                : RAG レス階層木経路探索
- bisect_history             : Markdown 履歴 / Git コミット履歴の自然言語ベイズ二分探索
- health_check               : デシジョンモデルプロバイダ設定・能力宣言・疎通確認

[ソート・仕訳・Pre-RAG 親切 UX ツール (v0.3+)]
- sort_documents             : タイトル曖昧・日付なし文書群の本文ベース並び替え
- triage_files               : 非破壊 Dry-run 既定の Open-Set フォルダ自動仕訳（プレビューで plan_token 発行、apply=true は既定拒否）
- apply_triage_moves         : 単回 plan_token を検証・消費し、指紋一致の承認済み移動だけを API 0 呼出で適用（Undo 記録付き）
- undo_triage                : 直前のファイル仕訳を 1 発で完全原状回復
- curate_for_rag             : 社内フォルダから RAG DB 登録用の最新版厳選・ゴミ/機密除外マニフェスト生成
- suggest_criterion_questions: 曖昧な「いい感じに並べて」要望に対し、2 択具体例質問で基準を特定する対話支援
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .akinator import AkinatorSearcher, Hypothesis
from .binary_bayes import ProbabilisticBinarySearch
from .capabilities import build_capability_report, infer_model_capabilities
from .config import PathfinderConfig, load_stage3_config, load_stage3_options
from .criterion_elicitor import CriterionElicitor
from .decision_filing import DecisionFiler, FolderTreeAdapter
from .decision_sort import DecisionSorter
from .plan_tokens import (
    UNPREVIEWED_APPLY_DISABLED,
    PlanTokenError,
    is_unpreviewed_apply_enabled,
    issue_plan_token,
)
from .prerag_curator import PreRAGCurator
from .providers import create_client, create_stage3_client
from .sprt import SPRTMonitor
from .tree_search import FileSystemTreeAdapter, Pathfinder
from .ux_ops import (
    apply_triage_moves_with_token,
    format_curation_plan_friendly,
    format_filing_plan_friendly,
    format_skipped_media_note,
    format_sort_plan_friendly,
    issue_triage_plan_token,
    load_directory_items,
    load_directory_items_report,
    undo_last_transaction,
)

MCP_PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "systemone-pathfinder", "version": "0.10.0"}

DEFAULT_TEXT_TAU_ACCEPT = 0.60
DEFAULT_TEXT_TAU_REJECT = 0.40
DEFAULT_VISUAL_TAU_ACCEPT = 0.95
DEFAULT_VISUAL_TAU_REJECT = 0.05


def resolve_triage_thresholds(
    items: List[Any],
    tau_accept: float | None = None,
    tau_reject: float | None = None,
) -> Tuple[float, float, str]:
    """テキスト既定 (0.60/0.40) と Paper 5 v1.1 視覚校正値 (0.95/0.05) を自動選択する。"""
    has_visual = any(bool(getattr(it, "content_parts", ())) for it in items)
    base_acc = DEFAULT_VISUAL_TAU_ACCEPT if has_visual else DEFAULT_TEXT_TAU_ACCEPT
    base_rej = DEFAULT_VISUAL_TAU_REJECT if has_visual else DEFAULT_TEXT_TAU_REJECT
    if tau_accept is not None or tau_reject is not None:
        return (
            float(tau_accept) if tau_accept is not None else base_acc,
            float(tau_reject) if tau_reject is not None else base_rej,
            "explicit",
        )
    return base_acc, base_rej, ("visual_calibrated" if has_visual else "text_default")


_INCLUDE_MEDIA_SCHEMA: Dict[str, Any] = {
    "type": "string",
    "enum": ["auto", "true", "false"],
    "description": (
        "Native visual support: 'auto' loads PNG/PDF (>=512px) only when the active decider is multimodal "
        "(text-only deciders safely fall back and report skipped_media), 'true' force-loads media, "
        "'false' (default) skips media."
    ),
    "default": "false",
}

DEFAULT_SORT_HYPOTHESES: Tuple[Hypothesis, ...] = (
    Hypothesis("chronological", "古い出来事から新しい出来事への時系列順（Chronological order: oldest first）"),
    Hypothesis("dependency", "前提知識・原因・初版から、応用・結果・最終版への論理・依存順（Prerequisite/draft to follow-up/final）"),
    Hypothesis("urgency", "緊急度・重要度が高い案件から先に見る優先順位（Critical/urgent items first）"),
    Hypothesis("readability", "短い概要メモから詳しい詳細仕様書への入門順（Brief overview before detailed spec）"),
)

_QUERY_LANG_TIP = (
    " Tip: with a local small model (e.g. strands-decider-e2b), phrase this in concise English "
    "or bilingual 'English / Japanese' keywords even if the user wrote Japanese, to maximize "
    "calibration accuracy."
)

TOOLS_SCHEMA: List[Dict[str, Any]] = [
    {
        "name": "search_tree",
        "description": (
            "Purpose: locate files in an unindexed local directory or documentation tree by topic with no "
            "Vector DB or index build, using calibrated -log(p) best-first search (and optional Modality-First "
            "native PNG/PDF leaf inspection). Use sort_documents to order files, bisect_history to find when "
            "something changed, and grep/glob when you know an exact string. "
            "Inputs: query (natural-language topic), optional root (default '.'), top_k (default 1), scoring_mode "
            "('normalized' default or 'noul_independent'), use_sprt (default false), sprt_leaf_only (optional; "
            "auto-enabled when use_sprt=true with visual media to prevent visual R@1 collapse), and include_media "
            "('auto'|'true'|'false', default 'false'). "
            "Outputs: JSON with targets (path, label, cumulative_cost, sufficiency_prob), expansions, leaf_checks, "
            "api_calls, sprt_leaf_only, skipped_low_resolution, and ux_summary. "
            "Constraints: read-only, never modifies/moves/deletes files; images <512px are skipped and reported; "
            "use English or bilingual queries on small local models (e.g. strands-decider-e2b). "
            "Errors: missing directory or invalid include_media/scoring_mode raises ValueError. "
            "Example: {\"query\":\"Beta-density SPRT\",\"root\":\".\",\"top_k\":2,\"include_media\":\"auto\"}."
        ),
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Natural-language search query." + _QUERY_LANG_TIP},
                "root": {"type": "string", "description": "Root directory path to search.", "default": "."},
                "top_k": {"type": "integer", "description": "Maximum targets to return (1-5 recommended).", "default": 1},
                "scoring_mode": {
                    "type": "string",
                    "enum": ["normalized", "noul_independent"],
                    "description": (
                        "normalized (default): sibling probabilities are normalized so folders are comparable. "
                        "noul_independent: each candidate is asked independently (robust when the model is "
                        "over-confident in wide folders)."
                    ),
                    "default": "normalized",
                },
                "use_sprt": {
                    "type": "boolean",
                    "description": "Enable conservative Beta-density SPRT early stopping.",
                    "default": False,
                },
                "sprt_leaf_only": {
                    "type": "boolean",
                    "description": (
                        "Optional override for leaf-only SPRT updates (default: auto-true when visual media is "
                        "loaded to avoid Paper 5 visual R@1 collapse, false for text-only)."
                    ),
                },
                "include_media": _INCLUDE_MEDIA_SCHEMA,
            },
            "required": ["query"],
        },
    },
    {
        "name": "bisect_history",
        "description": (
            "Purpose: find the moment an event or regression occurred in an ordered timeline via O(log N) "
            "Burnashev-Zigangirov Bayesian binary search over a Markdown/text log ('## ' sections) or Git "
            "commit history. Use search_tree for files by topic and grep/git log -S for exact strings. "
            "Inputs: query (event or change point), EITHER file_path (takes precedence) OR git_repo, optional "
            "max_commits (default 50), mode ('point' default or 'transition' for first change point), "
            "reprobe_votes (default 1), and symmetric_confirm (default false). "
            "Outputs: JSON with best_index, best_label, total_items, confidence, steps, stopped_by_direct_hit, "
            "and ux_summary. "
            "Constraints: read-only, never modifies git state or files. "
            "Errors: missing both file_path and git_repo, missing file, or git log failure raises ValueError/RuntimeError. "
            "Example: {\"query\":\"Switched to async HTTP client\",\"git_repo\":\".\",\"mode\":\"transition\"}."
        ),
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Event or change point to locate." + _QUERY_LANG_TIP},
                "file_path": {
                    "type": "string",
                    "description": "Path to a chronological Markdown/text log file (takes precedence over git_repo).",
                    "default": "",
                },
                "git_repo": {
                    "type": "string",
                    "description": "Path to a Git repository (used when file_path is empty).",
                    "default": "",
                },
                "max_commits": {
                    "type": "integer",
                    "description": "Maximum recent commits to inspect in git_repo (older commits are ignored).",
                    "default": 50,
                },
                "mode": {
                    "type": "string",
                    "enum": ["point", "transition"],
                    "description": "Search mode: point (direct match) or transition (first change point). Default point.",
                    "default": "point",
                },
                "reprobe_votes": {
                    "type": "integer",
                    "description": "Transition-mode repeated noul probes per pivot (median aggregation); default 1 (legacy).",
                    "default": 1,
                },
                "symmetric_confirm": {
                    "type": "boolean",
                    "description": "Transition-mode symmetric pre/post confirmation with re-confirm on conflict; default false.",
                    "default": False,
                },
            },
            "required": ["query"],
        },
    },
    {
        "name": "health_check",
        "description": (
            "Purpose: run a live connectivity ping against the configured System 1 decider and optional Stage 3 "
            "hybrid backend. In the unified sys1 mcp gateway, prefer sys1_capabilities first for zero-network "
            "4-quadrant inspection and call health_check (or sys1_capabilities with check_health=true) when you "
            "specifically need a live endpoint ping. "
            "Inputs: none ({}). "
            "Outputs: JSON with provider, endpoint, model, healthy, stage3_hybrid, capabilities, and ux_summary. "
            "Constraints: read-only, makes one live health check request, never exposes API keys or secrets. "
            "Errors: unreachable endpoint returns healthy=false cleanly rather than crashing. "
            "Example: {}."
        ),
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "sort_documents",
        "description": (
            "Purpose: sort unstructured text/Markdown (and optional PNG/PDF) files in a directory by body "
            "content causality or priority when filenames and timestamps are missing or messy, using Multi-Pivot "
            "+ HodgeRank. Use suggest_criterion_questions first if the user's ordering criterion is vague; use "
            "triage_files to move files and curate_for_rag to clean a RAG corpus. "
            "Inputs: directory, criterion (natural-language ordering rule), optional recursive (default false), "
            "max_files (default 30), and include_media ('auto'|'true'|'false', default 'false'). "
            "Outputs: JSON with ordered plan, needs_user_clarification pairs, ux_summary, skipped_media, "
            "media_report, and next_step_hint. "
            "Constraints: read-only; never renames, moves, or modifies files. "
            "Errors: missing directory or invalid include_media raises ValueError. "
            "Example: {\"directory\":\"./notes\",\"criterion\":\"From prerequisite draft to latest revision\"}."
        ),
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "directory": {"type": "string", "description": "Directory containing files to sort."},
                "criterion": {
                    "type": "string",
                    "description": "Natural-language ordering criterion (e.g., 'prerequisite to advanced', 'oldest draft to latest revision')." + _QUERY_LANG_TIP,
                },
                "recursive": {"type": "boolean", "description": "Include subdirectories.", "default": False},
                "max_files": {"type": "integer", "description": "Maximum files to sort (recommended <= 40).", "default": 30},
                "include_media": _INCLUDE_MEDIA_SCHEMA,
            },
            "required": ["directory", "criterion"],
        },
    },
    {
        "name": "triage_files",
        "description": (
            "Purpose: organize unsorted inbox files (text and optional PNG/PDF) into an existing folder hierarchy "
            "with Open-Set protection against junk, off-topic, and confidential misfiling. Automatically uses "
            "Paper 5 v1.1 calibrated visual thresholds (0.95/0.05) when visual media is loaded and text defaults "
            "(0.60/0.40) otherwise. v0.9.0 issues a plan-bound single-use token on preview (apply=false). "
            "Inputs: inbox_dir, target_root, optional criterion, apply (default false = non-destructive preview), "
            "journal_path (default '.sys1_undo_log.json'), max_files (default 30), include_media "
            "('auto'|'true'|'false'), and optional tau_accept / tau_reject overrides. "
            "Outputs: JSON with plan actions (including candidate_folders), ready_to_apply_moves, "
            "ambiguous_candidate_moves, plan_token, plan_hash, plan_expires_at_utc, effective_thresholds, "
            "ux_summary, skipped_media, transaction (when apply=true), and next_step_hint. "
            "Constraints: safe dry-run preview by default; MCP apply=true is DISABLED by default and returns "
            "UNPREVIEWED_APPLY_DISABLED (no model calls, no file moves) unless the environment explicitly sets "
            "SYS1_ALLOW_UNPREVIEWED_APPLY=1, which then routes through the same fingerprint/token/undo path. "
            "After user approval of a preview, pass plan_token plus a subset of ready_to_apply_moves (or a "
            "candidate from ambiguous_candidate_moves) to apply_triage_moves (0 API calls). "
            "Guarantees & boundaries: the token binds Plan Integrity, anti-substitution, Open-Set rejection, "
            "replay prevention and preview-to-apply TOCTOU checks; it is NOT proof of human consent (host MCP "
            "Elicitation/approval UI must confirm with the user) and cannot stop shell-level bypasses "
            "(OS permissions or workspace snapshots needed). "
            "Errors: missing inbox_dir or target_root raises ValueError; apply=true without opt-in returns "
            "UNPREVIEWED_APPLY_DISABLED JSON. "
            "Example: {\"inbox_dir\":\"./downloads\",\"target_root\":\"./workspace\",\"apply\":false,\"include_media\":\"auto\"}."
        ),
        "annotations": {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "inbox_dir": {"type": "string", "description": "Directory of unsorted incoming files."},
                "target_root": {"type": "string", "description": "Existing destination folder tree root."},
                "criterion": {
                    "type": "string",
                    "description": "Filing policy description." + _QUERY_LANG_TIP,
                    "default": "Organize documents into the most appropriate existing folder by topic and department.",
                },
                "apply": {
                    "type": "boolean",
                    "description": (
                        "Must stay false (default) for non-destructive preview + plan_token issuance. "
                        "MCP apply=true is disabled by default (UNPREVIEWED_APPLY_DISABLED); after user confirmation, "
                        "call apply_triage_moves(moves, plan_token=...) instead (apply=true works only when "
                        "SYS1_ALLOW_UNPREVIEWED_APPLY=1 is explicitly set)."
                    ),
                    "default": False,
                },
                "journal_path": {
                    "type": "string",
                    "description": "Path to transaction undo log JSON.",
                    "default": ".sys1_undo_log.json",
                },
                "max_files": {"type": "integer", "description": "Maximum inbox files to inspect.", "default": 30},
                "include_media": _INCLUDE_MEDIA_SCHEMA,
                "tau_accept": {
                    "type": "number",
                    "description": "Optional Open-Set accept threshold override (auto: 0.95 visual / 0.60 text).",
                },
                "tau_reject": {
                    "type": "number",
                    "description": "Optional Open-Set reject threshold override (auto: 0.05 visual / 0.40 text).",
                },
            },
            "required": ["inbox_dir", "target_root"],
        },
    },
    {
        "name": "undo_triage",
        "description": (
            "Purpose: revert the most recent applied triage_files / apply_triage_moves batch and restore all "
            "moved files to their original paths. Use undo_memory for sleep-memory stores and gate_undo for "
            "gatekeeper shadow/bundle/teach writes. "
            "Inputs: optional journal_path (default '.sys1_undo_log.json'). "
            "Outputs: JSON with ok, transaction_id, restored_count, message, and ux_summary. "
            "Constraints: mutates filesystem (moves files back); consumes one transaction per call. "
            "Errors: missing journal or empty history returns ok=false with a clear message. "
            "Example: {\"journal_path\":\".sys1_undo_log.json\"}."
        ),
        "annotations": {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "journal_path": {
                    "type": "string",
                    "description": "Path to transaction undo log JSON.",
                    "default": ".sys1_undo_log.json",
                },
            },
        },
    },
    {
        "name": "apply_triage_moves",
        "description": (
            "Purpose: execute user-confirmed triage moves from a triage_files(apply=false) preview with ZERO "
            "model API calls while logging every move (including plan_hash) for 1-command rollback via "
            "undo_triage. Prefer this over shell mv/Move-Item so the Undo journal stays intact. "
            "Inputs: plan_token (required, the single-use token returned by triage_files(apply=false)), moves "
            "(list of {src, dst_dir} selected from ready_to_apply_moves, or from ambiguous_candidate_moves when "
            "the user approves an ambiguous candidate), and optional journal_path (default '.sys1_undo_log.json'). "
            "Subsets of ready_to_apply_moves are allowed; a source can appear at most once. "
            "Outputs: on success JSON with ok=true, applied=true, transaction_id, moved_count, skipped_count, "
            "errors, plan_hash, plan_id, journal_path, plan, ux_summary, and next_step_hint; on rejection "
            "ok=false, applied=false, error_code, error, errors, moved_count=0, plan=[], ux_summary, and "
            "next_step_hint. "
            "Constraints: Fail-Closed (0 files moved) on any token/plan/TOCTOU/destination error; validates "
            "realpath, SHA-256, size, mtime_ns and lstat symlink state of each source plus the destination "
            "folder immediately before applying; tokens are single-use and expire (default 900s, "
            "SYS1_PLAN_TOKEN_TTL_SEC). Guarantees Plan Integrity, anti-substitution, Open-Set rejection, "
            "anti-replay and preview-to-apply TOCTOU detection; it is NOT cryptographic proof of human consent "
            "(host MCP Elicitation/approval UI is required) and cannot block direct shell moves (OS permissions "
            "or snapshots required). "
            "Errors: returns structured error_code JSON for TOKEN_REQUIRED, TOKEN_INVALID, TOKEN_EXPIRED, "
            "TOKEN_REUSED, PLAN_MISMATCH, TOCTOU_MODIFIED, DESTINATION_INVALID. "
            "Example: {\"plan_token\":\"s1pt1.<payload>.<sig>\",\"moves\":[{\"src\":\"./inbox/a.md\","
            "\"dst_dir\":\"./workspace/docs\"}],\"journal_path\":\"./.sys1_undo_log.json\"}."
        ),
        "annotations": {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "moves": {
                    "type": "array",
                    "description": (
                        "Confirmed moves: [{src: <file_path>, dst_dir: <existing_dir_path>}]. Must be a subset of "
                        "ready_to_apply_moves (or a previewed ambiguous candidate from ambiguous_candidate_moves)."
                    ),
                    "items": {
                        "type": "object",
                        "properties": {
                            "src": {"type": "string"},
                            "dst_dir": {"type": "string"},
                        },
                        "required": ["src", "dst_dir"],
                    },
                },
                "plan_token": {
                    "type": "string",
                    "description": (
                        "Required single-use plan-bound token returned by triage_files(apply=false). "
                        "Never reuse a token or apply a plan without showing the preview to the user first."
                    ),
                },
                "journal_path": {
                    "type": "string",
                    "description": "Path to transaction undo log JSON.",
                    "default": ".sys1_undo_log.json",
                },
            },
            "required": ["moves", "plan_token"],
        },
    },
    {
        "name": "curate_for_rag",
        "description": (
            "Purpose: clean a messy document folder BEFORE RAG / Vector DB ingestion by removing blank files and "
            "exact duplicates, filtering noise/personal/confidential files locally, clustering near-duplicate "
            "revisions, and marking the canonical latest version of each topic. Use curate_memory for long-running "
            "agent memory stores instead. "
            "Inputs: directory, optional policy, recursive (default true), max_files (default 80), "
            "stage3_escalation_mode ('always'|'uncertain_only'), stage3_symmetric (default false), and "
            "include_media ('auto'|'true'|'false', default 'false'). "
            "Outputs: JSON manifest (keep_latest / archive_stale / exclude_noise), stats, ux_summary (also "
            "friendly_report for backward compatibility), skipped_media, and media_report. "
            "Constraints: strictly read-only—never deletes or moves source files; Stage 2 stays local when "
            "Hybrid Pre-RAG Stage 3 is configured via .env. "
            "Errors: missing directory or invalid include_media raises ValueError. "
            "Example: {\"directory\":\"./company_docs\",\"recursive\":true,\"include_media\":\"auto\"}."
        ),
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "directory": {"type": "string", "description": "Root folder of candidate documents for RAG DB."},
                "policy": {
                    "type": "string",
                    "description": "Optional inclusion/exclusion policy." + _QUERY_LANG_TIP,
                    "default": (
                        "Accept official corporate policies, technical specs, guides, or operational rules. "
                        "Reject personal memos, junk/blank templates, office chores, and strictly confidential records."
                    ),
                },
                "recursive": {"type": "boolean", "description": "Scan subdirectories recursively.", "default": True},
                "max_files": {"type": "integer", "description": "Maximum documents to curate.", "default": 80},
                "stage3_escalation_mode": {
                    "type": "string",
                    "enum": ["always", "uncertain_only"],
                    "description": (
                        "Hybrid Pre-RAG only (Stage 3 configured via .env): escalate every multi-doc cluster "
                        "('always') or only uncertain clusters ('uncertain_only')."
                    ),
                    "default": "always",
                },
                "stage3_symmetric": {
                    "type": "boolean",
                    "description": "Hybrid Pre-RAG only: evaluate Stage 3 comparisons in both directions.",
                    "default": False,
                },
                "include_media": _INCLUDE_MEDIA_SCHEMA,
            },
            "required": ["directory"],
        },
    },
    {
        "name": "suggest_criterion_questions",
        "description": (
            "Purpose: run an interactive A-vs-B preference wizard (2-3 concrete Yes/No questions) when a user "
            "asks to 'sort these nicely' without stating a clear ordering rule, identifying the criterion ready "
            "for sort_documents. Skip it and call sort_documents directly if the criterion is already explicit. "
            "Inputs: directory (sample documents folder) and optional answers ([{pair_id, answer_yes}]). "
            "Outputs: JSON with status ('ask_user' with next_question & next_pair_id, or 'identified' with "
            "criterion_description & confidence), ux_summary, and next_step_hint. "
            "Constraints: read-only, inspects up to 12 sample text files; never moves or edits files. "
            "Errors: fewer than 2 text files returns status='error' with a clear ux_summary; missing dir raises ValueError. "
            "Example: {\"directory\":\"./notes\",\"answers\":[]}."
        ),
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "directory": {"type": "string", "description": "Directory containing sample documents."},
                "answers": {
                    "type": "array",
                    "description": (
                        "Previous user answers: list of {pair_id: str, answer_yes: bool}. "
                        "pair_id (returned as next_pair_id) is preferred; {question: str, answer_yes: bool} "
                        "is still accepted for backward compatibility."
                    ),
                    "items": {
                        "type": "object",
                        "properties": {
                            "pair_id": {"type": "string"},
                            "question": {"type": "string"},
                            "answer_yes": {"type": "boolean"},
                        },
                        "required": ["answer_yes"],
                    },
                    "default": [],
                },
            },
            "required": ["directory"],
        },
    },
]


def load_markdown_sections(file_path: Path) -> Tuple[List[str], List[str]]:
    """Markdown/テキストファイルを時系列セクション（items, labels）へ分割する。"""
    text = file_path.read_text(encoding="utf-8", errors="replace")
    parts = [s.strip() for s in re.split(r"(?m)^(?=## )", text) if s.strip()]
    if len(parts) < 2:
        parts = [s.strip() for s in re.split(r"\n\s*\n", text) if s.strip()]
    labels = [p.splitlines()[0].lstrip("# ").strip()[:60] for p in parts]
    return parts, labels


def load_git_commits(repo_path: Path, max_commits: int = 50) -> Tuple[List[str], List[str]]:
    """Git リポジトリの履歴を古い順（昇順）の (items, labels) として取得する。"""
    cmd = [
        "git",
        "-C",
        str(repo_path),
        "log",
        f"-n{max_commits}",
        "--reverse",
        "--stat=80",
        "--format=COMMIT %h | %ad | %s%n%b",
        "--date=short",
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"git log failed ({repo_path}): {proc.stderr.strip()}")
    raw = proc.stdout.strip()
    if not raw:
        return [], []
    blocks = [b.strip() for b in re.split(r"(?m)^(?=COMMIT )", raw) if b.strip()]
    labels = [b.splitlines()[0].replace("COMMIT ", "", 1)[:72] for b in blocks]
    return blocks, labels


def _plan_token_error_payload(
    error: PlanTokenError,
    *,
    journal_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Plan-Bound トークン契約の失敗を MCP ツール結果 JSON へ変換する（Fail-Closed）。"""
    reasons = {
        "TOKEN_REQUIRED": "プレビュー時の plan_token がありません",
        "TOKEN_INVALID": "plan_token が無効または改ざんされています",
        "TOKEN_EXPIRED": "plan_token の有効期限が切れています",
        "TOKEN_REUSED": "plan_token はすでに使用済みです",
        "PLAN_MISMATCH": "要求された移動がプレビュー済みの計画と一致しません",
        "TOCTOU_MODIFIED": "プレビュー後に移動元ファイルが変更されています",
        "DESTINATION_INVALID": "移動先フォルダが変更または消失しています",
        "UNPREVIEWED_APPLY_DISABLED": "プレビューなしの一括適用は既定で無効です",
    }
    hints = {
        "TOKEN_REQUIRED": "まず triage_files(apply=false) でプレビューし、返った plan_token を付けて apply_triage_moves を呼んでください。",
        "TOKEN_INVALID": "トークンを再利用せず、triage_files(apply=false) で新しいプレビューと plan_token を取得してください。",
        "TOKEN_EXPIRED": "有効期限が切れています。triage_files(apply=false) で再プレビューしてください。",
        "TOKEN_REUSED": "トークンは単回使用です。triage_files(apply=false) で再プレビューしてください。",
        "PLAN_MISMATCH": "ready_to_apply_moves（または ambiguous_candidate_moves）の範囲内だけを指定して再試行してください。",
        "TOCTOU_MODIFIED": "ファイルが変わっています。triage_files(apply=false) で再プレビューしてユーザー確認を取り直してください。",
        "DESTINATION_INVALID": "移動先フォルダを確認し、triage_files(apply=false) で再プレビューしてください。",
        "UNPREVIEWED_APPLY_DISABLED": "まず triage_files(apply=false) でプレビューし、ユーザー確認後に plan_token と moves を apply_triage_moves へ渡してください。",
    }
    label = reasons.get(error.code, "安全のため適用を停止しました")
    payload: Dict[str, Any] = {
        "schema_version": "1.0",
        "task_type": "decision_filing_apply",
        "ok": False,
        "applied": False,
        "error_code": error.code,
        "error": error.message,
        "errors": [f"{error.code}: {error.message}"],
        "transaction_id": None,
        "moved_count": 0,
        "skipped_count": 0,
        "plan": [],
        "ux_summary": (
            f"⚠️ 移動を実行できませんでした（{label}／{error.code}）。"
            "安全のため 1 件もファイルは移動していません。"
        ),
        "next_step_hint": hints.get(
            error.code, "triage_files(apply=false) で再プレビューしてください。"
        ),
    }
    if error.details:
        payload["details"] = dict(error.details)
    if journal_path is not None:
        payload["journal_path"] = str(journal_path)
    return payload


def execute_tool(name: str, arguments: Dict[str, Any], cfg: PathfinderConfig) -> Dict[str, Any]:
    """MCP ツールを実行し、構造化結果辞書を返す。"""
    client = create_client(cfg)

    if name == "health_check":
        healthy = client.health_check() if hasattr(client, "health_check") else True
        stage3_cfg = load_stage3_config()
        stage3_client = create_stage3_client(stage3_cfg)
        stage3_healthy = None
        if stage3_client is not None:
            stage3_healthy = (
                stage3_client.health_check() if hasattr(stage3_client, "health_check") else True
            )
        cap_report = build_capability_report(
            cfg,
            stage3_cfg=stage3_cfg,
            healthy=bool(healthy),
            stage3_healthy=bool(stage3_healthy) if stage3_client is not None else None,
            loaded_profiles=("core",),
        )
        return {
            "provider": cfg.provider,
            "endpoint": cfg.endpoint,
            "model": cfg.model,
            "healthy": bool(healthy),
            "stage3_hybrid": {
                "enabled": stage3_client is not None,
                "provider": stage3_cfg.provider if stage3_cfg is not None else None,
                "model": stage3_cfg.model if stage3_cfg is not None else None,
                "healthy": bool(stage3_healthy) if stage3_client is not None else None,
            },
            "capabilities": cap_report,
            "ux_summary": (
                f"{'✅ 疎通 OK' if healthy else '⚠️ 接続不可'}: {cfg.provider} / {cfg.model}。"
                + str(cap_report.get("ux_summary", ""))
            ),
        }

    if name == "search_tree":
        query = str(arguments["query"])
        root = Path(str(arguments.get("root", "."))).resolve()
        if not root.is_dir():
            raise ValueError(f"Directory not found: {root}")
        top_k = int(arguments.get("top_k", 1))
        scoring_mode = str(arguments.get("scoring_mode", "normalized"))
        use_sprt = bool(arguments.get("use_sprt", False))
        caps = infer_model_capabilities(cfg.provider, cfg.model, cfg.endpoint)
        include_media_mode = str(arguments.get("include_media", "false")).strip().lower()
        if include_media_mode not in ("auto", "true", "false"):
            raise ValueError("include_media must be 'auto', 'true', or 'false'")
        use_media = include_media_mode == "true" or (
            include_media_mode == "auto" and caps.is_multimodal
        )
        raw_leaf_only = arguments.get("sprt_leaf_only")
        effective_sprt_leaf_only = (
            bool(raw_leaf_only) if raw_leaf_only is not None else bool(use_media)
        )

        sprt = (
            SPRTMonitor(theta0=0.35, theta1=0.55, alpha=0.05, beta=0.10, mode="beta_density")
            if use_sprt
            else None
        )
        adapter = FileSystemTreeAdapter(root, include_media=use_media)
        finder = Pathfinder(
            client=client,
            adapter=adapter,
            temperature=cfg.temperature,
            prob_epsilon=cfg.prob_epsilon,
            stop_threshold=cfg.stop_threshold,
            max_expansions=cfg.max_expansions,
            max_depth=cfg.max_depth,
            scoring_mode=scoring_mode,  # type: ignore[arg-type]
            sprt_monitor=sprt,
            sprt_leaf_only=effective_sprt_leaf_only,
            sprt_min_observations=4,
        )
        res = finder.search(query=query, root_id=str(root), top_k=top_k)
        target_rows = [
            {
                "path": t.node.node_id,
                "label": t.node.label,
                "cumulative_cost": round(t.cumulative_cost, 4),
                "sufficiency_prob": round(t.sufficiency_prob, 4),
            }
            for t in res.targets
        ]
        if target_rows:
            top_hit = target_rows[0]
            ux_summary = (
                f"🔎 候補を {len(target_rows)} 件見つけました（最有力: {top_hit['label']} / "
                f"一致見込み {top_hit['sufficiency_prob']:.0%}、API {res.api_calls} 回）。"
            )
        elif res.stopped_by_sprt:
            ux_summary = f"🔎 該当候補なしと判断して早期打ち切りしました（API {res.api_calls} 回）。"
        else:
            ux_summary = (
                f"🔎 基準を満たす候補が見つかりませんでした（API {res.api_calls} 回）。"
                "キーワードを広げるか、日英併記クエリで再試行してみてください。"
            )
        payload: Dict[str, Any] = {
            "query": res.query,
            "provider": cfg.provider,
            "expansions": res.expansions,
            "leaf_checks": res.leaf_checks,
            "api_calls": res.api_calls,
            "total_latency_ms": round(res.total_latency_ms, 1),
            "stopped_by_sprt": res.stopped_by_sprt,
            "sprt_leaf_only": effective_sprt_leaf_only,
            "include_media": include_media_mode,
            "decider_multimodal": caps.is_multimodal,
            "media_loaded": use_media,
            "skipped_low_resolution": list(getattr(adapter, "skipped_low_res", [])),
            "targets": target_rows,
            "ux_summary": ux_summary,
        }
        if not res.targets:
            payload["hint"] = (
                "候補が閾値に届きませんでした。英語キーワードまたは日英併記クエリでの再検索を"
                "お試しください（例: '探索の打ち切り early stopping SPRT'）。"
            )
        return payload

    if name == "bisect_history":
        query = str(arguments["query"])
        file_path = str(arguments.get("file_path", "")).strip()
        git_repo = str(arguments.get("git_repo", "")).strip()
        max_commits = int(arguments.get("max_commits", 50))

        if file_path:
            try:
                items, labels = load_markdown_sections(Path(file_path).resolve())
            except FileNotFoundError as exc:
                raise ValueError(f"指定したファイルが見つかりません: {file_path}") from exc
        elif git_repo:
            items, labels = load_git_commits(Path(git_repo).resolve(), max_commits=max_commits)
        else:
            raise ValueError("Either file_path or git_repo must be provided.")

        if not items:
            return {
                "query": query,
                "error": "No ordered entries found.",
                "ux_summary": "ℹ️ 探索対象となる時系列エントリが見つかりませんでした。",
            }

        bisect_mode = str(arguments.get("mode", "point"))
        if bisect_mode not in ("point", "transition"):
            raise ValueError("mode must be 'point' or 'transition'")
        pbs = ProbabilisticBinarySearch(
            client=client,
            error_floor=0.08,
            stop_confidence=0.80,
            max_steps=16,
            mode=bisect_mode,  # type: ignore[arg-type]
            reprobe_votes=int(arguments.get("reprobe_votes", 1)),
            symmetric_confirm=bool(arguments.get("symmetric_confirm", False)),
        )
        b_res = pbs.search(query=query, items=items, labels=labels)
        return {
            "query": b_res.query,
            "provider": cfg.provider,
            "total_items": len(items),
            "mode": bisect_mode,
            "reprobe_votes": int(arguments.get("reprobe_votes", 1)),
            "symmetric_confirm": bool(arguments.get("symmetric_confirm", False)),
            "best_index": b_res.best_index,
            "best_label": b_res.best_label,
            "confidence": round(b_res.confidence, 4),
            "steps": b_res.steps,
            "stopped_by_direct_hit": b_res.stopped_by_direct_hit,
            "total_latency_ms": round(b_res.total_latency_ms, 1),
            "ux_summary": (
                f"🧭 変化点候補を特定しました: [{b_res.best_index + 1}/{len(items)}] {b_res.best_label}"
                f"（確信度 {b_res.confidence:.0%}・{b_res.steps} ステップ）。"
            ),
        }

    if name == "sort_documents":
        directory = Path(str(arguments["directory"])).resolve()
        criterion = str(arguments["criterion"])
        recursive = bool(arguments.get("recursive", False))
        max_files = int(arguments.get("max_files", 30))

        caps = infer_model_capabilities(cfg.provider, cfg.model, cfg.endpoint)
        sort_items, media_report = load_directory_items_report(
            directory,
            recursive=recursive,
            max_files=max_files,
            include_media=arguments.get("include_media", "false"),
            capabilities=caps,
        )
        skipped_media = media_report["skipped_media"]
        skipped_note = format_skipped_media_note(skipped_media)
        if not sort_items:
            summary = f"対象ディレクトリに並び替え可能なテキストファイルが見つかりませんでした: {directory}"
            if skipped_note:
                summary = f"{summary}\n{skipped_note}"
            return {
                "ux_summary": summary,
                "plan": [],
                "skipped_media": skipped_media,
                "skipped_media_note": skipped_note,
            }

        sorter = DecisionSorter(
            client=client,
            max_api_calls=300,
            adaptive_stage2_ratio=3.0,
            seed=42,
        )
        sort_plan = sorter.sort(sort_items, criterion=criterion)
        out = sort_plan.to_dict()
        ux_text = format_sort_plan_friendly(sort_plan, sort_items)
        if skipped_note:
            ux_text = f"{ux_text}\n{skipped_note}"
        out["ux_summary"] = ux_text
        out["skipped_media"] = skipped_media
        out["skipped_media_note"] = skipped_note
        out["media_report"] = media_report
        out["next_step_hint"] = (
            "並び順をユーザーへ見やすく提示してください。'needs_user_clarification' がある場合は、そのペアだけ確認を促してください。"
        )
        return out

    if name == "triage_files":
        inbox_dir = Path(str(arguments["inbox_dir"])).resolve()
        target_root = Path(str(arguments["target_root"])).resolve()
        criterion = str(
            arguments.get(
                "criterion",
                "Organize documents into the most appropriate existing folder by topic and department.",
            )
        )
        do_apply = bool(arguments.get("apply", False))
        journal_path = Path(str(arguments.get("journal_path", ".sys1_undo_log.json"))).resolve()
        max_files = int(arguments.get("max_files", 30))
        if do_apply and not is_unpreviewed_apply_enabled():
            err = PlanTokenError(
                UNPREVIEWED_APPLY_DISABLED,
                "triage_files(apply=true) is disabled by default for MCP; preview first and use "
                "apply_triage_moves(plan_token=...) or set SYS1_ALLOW_UNPREVIEWED_APPLY=1 explicitly.",
            )
            return _plan_token_error_payload(err, journal_path=journal_path)

        caps = infer_model_capabilities(cfg.provider, cfg.model, cfg.endpoint)
        triage_items, media_report = load_directory_items_report(
            inbox_dir,
            recursive=False,
            max_files=max_files,
            include_media=arguments.get("include_media", "false"),
            capabilities=caps,
        )
        skipped_media = media_report["skipped_media"]
        skipped_note = format_skipped_media_note(skipped_media)
        if not triage_items:
            issued_empty = issue_plan_token(approved_ready_moves=[], ambiguous_allowed_targets=[])
            summary = f"仕訳対象のファイルが見つかりませんでした: {inbox_dir}"
            if skipped_note:
                summary = f"{summary}\n{skipped_note}"
            return {
                "ux_summary": summary,
                "plan": [],
                "applied": False,
                "ready_to_apply_moves": [],
                "ambiguous_candidate_moves": [],
                "plan_token": issued_empty.token,
                "plan_hash": issued_empty.plan_hash,
                "plan_id": issued_empty.plan_id,
                "plan_expires_at_utc": issued_empty.expires_at_utc,
                "skipped_media": skipped_media,
                "skipped_media_note": skipped_note,
            }

        raw_tau_acc = arguments.get("tau_accept")
        raw_tau_rej = arguments.get("tau_reject")
        tau_accept, tau_reject, thr_mode = resolve_triage_thresholds(
            triage_items,
            tau_accept=float(raw_tau_acc) if raw_tau_acc is not None else None,
            tau_reject=float(raw_tau_rej) if raw_tau_rej is not None else None,
        )
        folder_adapter = FolderTreeAdapter.from_filesystem(target_root, view_mode="view_b_folder_summary")
        filer = DecisionFiler(
            client=client,
            adapter=folder_adapter,
            top_m=3,
            tau_accept=tau_accept,
            tau_reject=tau_reject,
            max_api_calls=400,
        )
        filing_plan = filer.file_items(triage_items, root_id=str(target_root), criterion=criterion)
        issued, ready_moves, ambiguous_moves = issue_triage_plan_token(filing_plan)
        applied = None
        if do_apply:
            try:
                applied = apply_triage_moves_with_token(
                    ready_moves, issued.token, journal_path
                )
            except PlanTokenError as err:
                return _plan_token_error_payload(err, journal_path=journal_path)

        out = filing_plan.to_dict()
        out["applied"] = do_apply
        out["effective_thresholds"] = {
            "tau_accept": tau_accept,
            "tau_reject": tau_reject,
            "mode": thr_mode,
        }
        out["plan_hash"] = issued.plan_hash
        out["plan_id"] = issued.plan_id
        out["plan_expires_at_utc"] = issued.expires_at_utc
        if not do_apply:
            out["plan_token"] = issued.token
            out["ready_to_apply_moves"] = ready_moves
            out["ambiguous_candidate_moves"] = ambiguous_moves
        if applied is not None:
            out["transaction"] = {
                "transaction_id": applied.transaction_id,
                "moved_count": applied.moved_count,
                "skipped_review_count": sum(
                    1 for act in filing_plan.actions if act.decision == "ambiguous"
                ),
                "skipped_open_set_count": sum(
                    1 for act in filing_plan.actions if act.decision == "reject_open_set"
                ),
                "journal_path": applied.journal_path,
                "plan_hash": applied.plan_hash,
                "plan_id": applied.plan_id,
            }
        ux_text = format_filing_plan_friendly(
            filing_plan,
            triage_items,
            target_root=target_root,
            applied=applied,
            channel="mcp",
        )
        if skipped_note:
            ux_text = f"{ux_text}\n{skipped_note}"
        out["ux_summary"] = ux_text
        out["skipped_media"] = skipped_media
        out["skipped_media_note"] = skipped_note
        out["media_report"] = media_report
        out["next_step_hint"] = (
            f"移動を完了しました。元に戻したい場合は undo_triage(journal_path='{journal_path}') を呼んでください。"
            if do_apply
            else (
                "これは非破壊プレビュー（Dry-run）です。ユーザーへ提案を見せ、承認されたら plan_token と "
                "ready_to_apply_moves（部分集合可）を apply_triage_moves へ渡して API 0 回で適用してください。"
                "曖昧候補は ambiguous_candidate_moves の範囲内のみ指定できます。"
            )
        )
        return out

    if name == "undo_triage":
        journal_path = Path(str(arguments.get("journal_path", ".sys1_undo_log.json"))).resolve()
        res_undo = dict(undo_last_transaction(journal_path))
        res_undo["ux_summary"] = str(res_undo.get("message", ""))
        return res_undo

    if name == "apply_triage_moves":
        raw_moves = arguments.get("moves")
        journal_path = Path(str(arguments.get("journal_path", ".sys1_undo_log.json"))).resolve()
        try:
            move_summary = apply_triage_moves_with_token(
                raw_moves, arguments.get("plan_token"), journal_path
            )
        except PlanTokenError as err:
            return _plan_token_error_payload(err, journal_path=journal_path)
        return {
            "schema_version": "1.0",
            "task_type": "decision_filing_apply",
            "ok": True,
            "applied": True,
            "transaction_id": move_summary.transaction_id,
            "moved_count": move_summary.moved_count,
            "skipped_count": move_summary.skipped_count,
            "errors": move_summary.errors,
            "plan_hash": move_summary.plan_hash,
            "plan_id": move_summary.plan_id,
            "journal_path": move_summary.journal_path,
            "plan": [
                {"item_id": m["src"], "rank_or_folder": m["dst"], "status": "moved"}
                for m in move_summary.moves
            ],
            "ux_summary": (
                f"🚚 仕訳を適用しました（移動: {move_summary.moved_count} 件 / 復元コマンド: sys1-find undo）"
                if move_summary.moved_count
                else "🚚 移動できるファイルがありませんでした（パスをご確認ください）。"
            ),
            "next_step_hint": (
                f"元に戻すには undo_triage(journal_path='{journal_path}') を呼んでください。"
            ),
        }

    if name == "curate_for_rag":
        directory = Path(str(arguments["directory"])).resolve()
        policy = str(
            arguments.get(
                "policy",
                "Accept official corporate policies, technical specs, guides, or operational rules. "
                "Reject personal memos, junk/blank templates, office chores, and strictly confidential records.",
            )
        )
        recursive = bool(arguments.get("recursive", True))
        max_files = int(arguments.get("max_files", 80))

        caps = infer_model_capabilities(cfg.provider, cfg.model, cfg.endpoint)
        curate_items, media_report = load_directory_items_report(
            directory,
            recursive=recursive,
            max_files=max_files,
            include_media=arguments.get("include_media", "false"),
            capabilities=caps,
        )
        skipped_media = media_report["skipped_media"]
        skipped_note = format_skipped_media_note(skipped_media)
        if not curate_items:
            summary = f"対象ディレクトリに文書が見つかりませんでした: {directory}"
            if skipped_note:
                summary = f"{summary}\n{skipped_note}"
            return {
                "ux_summary": summary,
                "manifest": [],
                "skipped_media": skipped_media,
                "skipped_media_note": skipped_note,
            }

        # Hybrid Pre-RAG (Issue #10): .env から自動検出（シークレットは引数に取らない）
        stage3_escalation, stage3_symmetric = load_stage3_options()
        if arguments.get("stage3_escalation_mode"):
            esc_val = str(arguments["stage3_escalation_mode"])
            if esc_val in ("always", "uncertain_only"):
                stage3_escalation = esc_val  # type: ignore[assignment]
        if "stage3_symmetric" in arguments and arguments["stage3_symmetric"] is not None:
            stage3_symmetric = bool(arguments["stage3_symmetric"])
        stage3_client = create_stage3_client(load_stage3_config())

        curator = PreRAGCurator(
            client=client,
            max_api_calls=300,
            seed=42,
            stage3_client=stage3_client,
            stage3_escalation_mode=stage3_escalation,
            stage3_symmetric_eval=stage3_symmetric,
        )
        curation_plan = curator.curate(curate_items, policy=policy)
        out = curation_plan.to_dict()
        report = format_curation_plan_friendly(curation_plan)
        if skipped_note:
            report = f"{report}\n{skipped_note}"
        out["ux_summary"] = report
        out["friendly_report"] = report
        out["skipped_media"] = skipped_media
        out["skipped_media_note"] = skipped_note
        out["media_report"] = media_report
        out["next_step_hint"] = (
            "keep_latest と判定されたファイルだけを RAG DB へ登録してください（元ファイルは一切変更していません）。"
        )
        return out

    if name == "suggest_criterion_questions":
        directory = Path(str(arguments["directory"])).resolve()
        raw_answers = arguments.get("answers") or []
        sample_items = load_directory_items(directory, recursive=False, max_files=12)
        if len(sample_items) < 2:
            return {
                "status": "error",
                "ux_summary": "基準を聞き出すには対象フォルダに 2 件以上のテキストファイルが必要です。",
            }

        hypotheses = list(DEFAULT_SORT_HYPOTHESES)
        elicitor = CriterionElicitor(client=client, stop_confidence=0.80, max_api_calls=60)
        entries = elicitor.generate_sort_question_entries(sample_items, max_pairs=8)
        cand_questions = [e["question"] for e in entries]
        question_by_pair_id = {e["pair_id"]: e["question"] for e in entries}
        pair_id_by_question = {e["question"]: e["pair_id"] for e in entries}
        searcher = AkinatorSearcher(client=client, stop_confidence=0.80)
        matrix, _ = searcher.build_likelihood_matrix(hypotheses, cand_questions)

        posterior: Dict[str, float] = {h.hyp_id: 1.0 / len(hypotheses) for h in hypotheses}
        asked: set[str] = set()
        for ans_obj in raw_answers:
            # pair_id を優先して照合する（質問文の完全一致に依存しない）
            pair_id = str(ans_obj.get("pair_id", "") or "")
            q_str = str(ans_obj.get("question", ""))
            if pair_id and pair_id in question_by_pair_id:
                q_str = question_by_pair_id[pair_id]
            ans_yes = bool(ans_obj.get("answer_yes", True))
            if q_str in matrix:
                asked.add(q_str)
                updated: Dict[str, float] = {}
                for h_id, p_h in posterior.items():
                    p_yes = matrix[q_str][h_id]
                    lik = p_yes if ans_yes else (1.0 - p_yes)
                    updated[h_id] = p_h * min(max(lik, 1e-6), 1.0 - 1e-6)
                norm = sum(updated.values()) or 1.0
                posterior = {k: v / norm for k, v in updated.items()}

        top_id = max(posterior, key=lambda k: posterior[k])
        top_conf = posterior[top_id]
        asked_pair_ids = {pair_id_by_question[q] for q in asked if q in pair_id_by_question}
        remaining = [
            q for q in cand_questions
            if q not in asked and pair_id_by_question.get(q) not in asked_pair_ids
        ]

        if top_conf >= 0.80 or not remaining or len(asked) >= 3:
            chosen = next(h for h in hypotheses if h.hyp_id == top_id)
            return {
                "status": "identified",
                "criterion_id": chosen.hyp_id,
                "criterion_description": chosen.description,
                "confidence": round(top_conf, 4),
                "questions_answered": len(asked),
                "ux_summary": f"✅ 並び替え方針を『{chosen.description}』と特定しました！このまま sort_documents へ進めます。",
                "next_step_hint": "特定された criterion_description を使って sort_documents を呼び出してください。",
            }

        best_q, best_ig = searcher._select_max_ig_question(posterior, remaining, matrix)
        return {
            "status": "ask_user",
            "next_question": best_q,
            "next_pair_id": pair_id_by_question.get(best_q, ""),
            "expected_info_gain_bits": round(best_ig, 4),
            "current_top_guess": top_id,
            "current_confidence": round(top_conf, 4),
            "ux_summary": f"💡 方針を絞り込むため、ユーザーへ次の 2 択質問を 1 つだけ聞いてください:\n{best_q}",
            "next_step_hint": (
                "ユーザーの Yes/No 回答を {pair_id, answer_yes} として answers 配列へ追記し、"
                "もう一度 suggest_criterion_questions を呼んでください。"
            ),
        }

    raise ValueError(f"Unknown tool: {name}")


def handle_jsonrpc_message(msg: Dict[str, Any], cfg: PathfinderConfig) -> Dict[str, Any] | None:
    """単一の JSON-RPC 2.0 リクエストを処理し、レスポンス辞書（通知時は None）を返す。"""
    req_id = msg.get("id")
    method = msg.get("method", "")
    params = msg.get("params") or {}

    if method == "notifications/initialized" or req_id is None:
        return None

    try:
        result: Dict[str, Any]
        if method == "initialize":
            result = {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": SERVER_INFO,
            }
        elif method == "tools/list":
            result = {"tools": TOOLS_SCHEMA}
        elif method == "tools/call":
            tool_name = str(params.get("name", ""))
            tool_args = params.get("arguments") or {}
            tool_out = execute_tool(tool_name, tool_args, cfg)
            result = {
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps(tool_out, ensure_ascii=False, indent=2),
                    }
                ],
                "isError": False,
            }
        elif method == "ping":
            result = {}
        else:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Method not found: {method}"},
            }
        return {"jsonrpc": "2.0", "id": req_id, "result": result}
    except Exception as exc:  # noqa: BLE001
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32000, "message": str(exc)},
        }


def _force_utf8_stdio() -> None:
    """MCP (JSON-RPC over stdio) は UTF-8 固定のため、OS のコードページを無視する。

    Windows の cp932 コンソールでも日本語・絵文字の読み書きでクラッシュしない。
    `reconfigure` を持たないストリーム(テスト用 io.StringIO 等)は安全にスキップする。
    """
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (ValueError, OSError):
            pass


def run_stdio_server(cfg: PathfinderConfig) -> int:
    """改行区切り JSON-RPC 2.0 over stdio で MCP サーバーを起動する。"""
    _force_utf8_stdio()
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            err = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
            sys.stdout.write(json.dumps(err, ensure_ascii=False) + "\n")
            sys.stdout.flush()
            continue

        resp = handle_jsonrpc_message(msg, cfg)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()
    return 0
