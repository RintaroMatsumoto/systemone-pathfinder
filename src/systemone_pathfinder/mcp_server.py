"""外部依存ゼロの組み込み MCP (Model Context Protocol) stdio サーバー（v0.7.0）。

Claude Code / Cursor / OpenCode / Antigravity 等の MCP クライアントから
`sys1-find mcp` として起動し、以下の 9 ツールを JSON-RPC 2.0 (stdio) で提供する
（全ドメイン統合サーバーは `sys1 mcp` を推奨）：

[検索・診断ツール (v0.2 互換)]
- search_tree                : RAG レス階層木経路探索
- bisect_history             : Markdown 履歴 / Git コミット履歴の自然言語ベイズ二分探索
- health_check               : デシジョンモデルプロバイダ設定・能力宣言・疎通確認

[ソート・仕訳・Pre-RAG 親切 UX ツール (v0.3+)]
- sort_documents             : タイトル曖昧・日付なし文書群の本文ベース並び替え
- triage_files               : 非破壊 Dry-run 既定の Open-Set フォルダ自動仕訳（apply 時 Undo 記録）
- apply_triage_moves         : 承認済み移動プランを API 0 呼出で適用（Undo 記録付き）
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
from typing import Any, Dict, List, Tuple

from .akinator import AkinatorSearcher, Hypothesis
from .binary_bayes import ProbabilisticBinarySearch
from .capabilities import build_capability_report, infer_model_capabilities
from .config import PathfinderConfig, load_stage3_config, load_stage3_options
from .criterion_elicitor import CriterionElicitor
from .decision_filing import DecisionFiler, FolderTreeAdapter
from .decision_sort import DecisionSorter
from .prerag_curator import PreRAGCurator
from .providers import create_client, create_stage3_client
from .sprt import SPRTMonitor
from .tree_search import FileSystemTreeAdapter, Pathfinder
from .ux_ops import (
    apply_explicit_moves,
    apply_filing_plan,
    format_curation_plan_friendly,
    format_filing_plan_friendly,
    format_skipped_media_note,
    format_sort_plan_friendly,
    load_directory_items,
    load_directory_items_report,
    undo_last_transaction,
)

MCP_PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "systemone-pathfinder", "version": "0.7.0"}

_INCLUDE_MEDIA_SCHEMA: Dict[str, Any] = {
    "type": "string",
    "enum": ["auto", "true", "false"],
    "description": (
        "v0.7.0 native visual support: 'auto' (default false here for backward compatibility: use 'auto' to "
        "load PNG/PDF only when the active decider is multimodal), 'true' force-load media, or 'false' skip media."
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
            "Locate files in an unindexed local directory or documentation tree by topic, with no "
            "Vector DB and no index build: a calibrated System 1 decision model scores folders and "
            "files with -log(p) best-first search. READ-ONLY - returns candidate paths with "
            "sufficiency scores and never modifies, moves or deletes files. Use it when you only "
            "have a fuzzy description of what you are looking for; use sort_documents to ORDER a "
            "known set of documents, bisect_history to find WHEN something changed in a timeline, "
            "and plain glob/grep when you already know an exact filename or string. Returns the "
            "ranked targets plus expansions and API-call counts."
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
                "include_media": _INCLUDE_MEDIA_SCHEMA,
            },
            "required": ["query"],
        },
    },
    {
        "name": "bisect_history",
        "description": (
            "Find the moment an event happened in a timeline: an O(log N) Burnashev-Zigangirov "
            "Bayesian binary search that asks a System 1 model 'does the event occur before or "
            "after this point?'. Works on a chronological Markdown/text log (split by '## ' "
            "headings; pass file_path) or on a Git commit history (pass git_repo, optionally "
            "max_commits). READ-ONLY - only reads the file or git log. Use it for questions like "
            "'when did the retry logic start failing'; use search_tree to find a file by content, "
            "and grep / git log -S when you have an exact string to match. Provide one source: "
            "file_path takes precedence over git_repo. Returns the identified index or commit, its "
            "label, the posterior confidence and the questions asked."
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
            "Check the active Decision Model configuration and connectivity before running the "
            "other tools (provider, model, endpoint reachability). READ-ONLY and side-effect "
            "free; takes no arguments. Also returns a stage3_hybrid summary "
            "(enabled / provider / model / healthy) for the optional Hybrid Pre-RAG escalation, "
            "without exposing API keys or raw URL parameters. Returns "
            "{provider, endpoint, model, healthy, stage3_hybrid}."
        ),
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "sort_documents",
        "description": (
            "Sort unstructured text/Markdown files in a directory by their body content "
            "(even when filenames and timestamps are messy or missing), using zero-output-token "
            "System 1 relative comparison + HodgeRank. READ-ONLY: returns the ordering, a "
            "human-friendly summary, and any ambiguous pairs for user review; nothing is renamed or moved. "
            "Use it to ORDER a folder; to MOVE files into folders use triage_files, and to CLEAN a corpus "
            "before RAG ingestion use curate_for_rag."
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
            "Organize inbox files into an existing target folder hierarchy using two-layer Open-Set "
            "classification (protects against junk/off-topic/confidential misfiling). "
            "SAFE BY DEFAULT: dry-run preview only unless apply=true is explicitly passed, and every "
            "applied move is logged for 1-click undo via undo_triage. MUTATES FILES only with apply=true. "
            "After the user approves a preview, prefer apply_triage_moves (0 API calls) over re-running "
            "this tool with apply=true."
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
                    "description": "If false (default), returns a non-destructive preview only. Set true ONLY after user confirms.",
                    "default": False,
                },
                "journal_path": {
                    "type": "string",
                    "description": "Path to transaction undo log JSON.",
                    "default": ".sys1_undo_log.json",
                },
                "max_files": {"type": "integer", "description": "Maximum inbox files to inspect.", "default": 30},
                "include_media": _INCLUDE_MEDIA_SCHEMA,
            },
            "required": ["inbox_dir", "target_root"],
        },
    },
    {
        "name": "undo_triage",
        "description": (
            "Safely undo the most recent applied triage_files transaction and restore all moved files "
            "to their original paths. MUTATES FILES (moves them back). Use it immediately after a wrong "
            "apply; the transaction is consumed so each call reverts one batch."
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
            "Apply already-confirmed triage moves WITHOUT calling the model again (0 API calls). "
            "Every move is recorded in the Undo journal, so undo_triage restores it. Use this after the "
            "user approves a triage_files dry-run preview instead of moving files with mv/Move-Item. "
            "MUTATES FILES. Invalid sources or destination directories are skipped and reported, never guessed."
        ),
        "annotations": {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "moves": {
                    "type": "array",
                    "description": "Confirmed moves: [{src: <file_path>, dst_dir: <existing_dir_path>}].",
                    "items": {
                        "type": "object",
                        "properties": {
                            "src": {"type": "string"},
                            "dst_dir": {"type": "string"},
                        },
                        "required": ["src", "dst_dir"],
                    },
                },
                "journal_path": {
                    "type": "string",
                    "description": "Path to transaction undo log JSON.",
                    "default": ".sys1_undo_log.json",
                },
            },
            "required": ["moves"],
        },
    },
    {
        "name": "curate_for_rag",
        "description": (
            "Clean a messy folder BEFORE ingesting it into a RAG / Vector DB: drop blank files and "
            "exact duplicates, filter junk / personal memos / confidential records with a System 1 "
            "gate, cluster near-duplicate revisions without metadata, and mark the canonical latest "
            "version of each topic. READ-ONLY - never deletes or moves source files; it returns a "
            "manifest where each document is keep_latest, archive_stale (with superseded_by) or "
            "exclude_noise, plus ux_summary / stats / next_step_hint. Use it before RAG ingestion; "
            "use sort_documents for a plain ordering of one folder and triage_files to physically "
            "move files into folders. Optional Hybrid Pre-RAG (configured via .env): Stage 2 stays "
            "local while Stage 3 revision judging can escalate to a stronger model; "
            "stage3_escalation_mode and stage3_symmetric tune that."
        ),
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
            "Interactive A-vs-B criterion wizard for ambiguous user requests like 'sort these nicely'. "
            "Given a directory and optional prior Yes/No answers, either returns the single most informative "
            "A-vs-B example question to ask the user next, or returns the identified criterion ready for "
            "sort_documents. READ-ONLY (reads sample documents only). Call it only when the criterion is "
            "vague; if the user already stated an explicit criterion, call sort_documents directly."
        ),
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
            "capabilities": build_capability_report(
                cfg,
                stage3_cfg=stage3_cfg,
                healthy=bool(healthy),
                stage3_healthy=bool(stage3_healthy) if stage3_client is not None else None,
                loaded_profiles=("core",),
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
        )
        res = finder.search(query=query, root_id=str(root), top_k=top_k)
        payload: Dict[str, Any] = {
            "query": res.query,
            "provider": cfg.provider,
            "expansions": res.expansions,
            "leaf_checks": res.leaf_checks,
            "api_calls": res.api_calls,
            "total_latency_ms": round(res.total_latency_ms, 1),
            "stopped_by_sprt": res.stopped_by_sprt,
            "include_media": include_media_mode,
            "decider_multimodal": caps.is_multimodal,
            "media_loaded": use_media,
            "skipped_low_resolution": list(getattr(adapter, "skipped_low_res", [])),
            "targets": [
                {
                    "path": t.node.node_id,
                    "label": t.node.label,
                    "cumulative_cost": round(t.cumulative_cost, 4),
                    "sufficiency_prob": round(t.sufficiency_prob, 4),
                }
                for t in res.targets
            ],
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
            return {"query": query, "error": "No ordered entries found."}

        pbs = ProbabilisticBinarySearch(
            client=client,
            error_floor=0.08,
            stop_confidence=0.80,
            max_steps=16,
            mode=str(arguments.get("mode", "point")),
            reprobe_votes=int(arguments.get("reprobe_votes", 1)),
            symmetric_confirm=bool(arguments.get("symmetric_confirm", False)),
        )
        res = pbs.search(query=query, items=items, labels=labels)
        return {
            "query": res.query,
            "provider": cfg.provider,
            "total_items": len(items),
            "mode": str(arguments.get("mode", "point")),
            "reprobe_votes": int(arguments.get("reprobe_votes", 1)),
            "symmetric_confirm": bool(arguments.get("symmetric_confirm", False)),
            "best_index": res.best_index,
            "best_label": res.best_label,
            "confidence": round(res.confidence, 4),
            "steps": res.steps,
            "stopped_by_direct_hit": res.stopped_by_direct_hit,
            "total_latency_ms": round(res.total_latency_ms, 1),
        }

    if name == "sort_documents":
        directory = Path(str(arguments["directory"])).resolve()
        criterion = str(arguments["criterion"])
        recursive = bool(arguments.get("recursive", False))
        max_files = int(arguments.get("max_files", 30))

        caps = infer_model_capabilities(cfg.provider, cfg.model, cfg.endpoint)
        items, media_report = load_directory_items_report(
            directory,
            recursive=recursive,
            max_files=max_files,
            include_media=arguments.get("include_media", "false"),
            capabilities=caps,
        )
        skipped_media = media_report["skipped_media"]
        skipped_note = format_skipped_media_note(skipped_media)
        if not items:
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
        plan = sorter.sort(items, criterion=criterion)
        out = plan.to_dict()
        ux_text = format_sort_plan_friendly(plan, items)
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

        caps = infer_model_capabilities(cfg.provider, cfg.model, cfg.endpoint)
        items, media_report = load_directory_items_report(
            inbox_dir,
            recursive=False,
            max_files=max_files,
            include_media=arguments.get("include_media", "false"),
            capabilities=caps,
        )
        skipped_media = media_report["skipped_media"]
        skipped_note = format_skipped_media_note(skipped_media)
        if not items:
            summary = f"仕訳対象のファイルが見つかりませんでした: {inbox_dir}"
            if skipped_note:
                summary = f"{summary}\n{skipped_note}"
            return {
                "ux_summary": summary,
                "plan": [],
                "skipped_media": skipped_media,
                "skipped_media_note": skipped_note,
            }

        adapter = FolderTreeAdapter.from_filesystem(target_root, view_mode="view_b_folder_summary")
        filer = DecisionFiler(
            client=client,
            adapter=adapter,
            top_m=3,
            tau_accept=0.60,
            tau_reject=0.40,
            max_api_calls=400,
        )
        plan = filer.file_items(items, root_id=str(target_root), criterion=criterion)
        applied = apply_filing_plan(plan, journal_path=journal_path) if do_apply else None

        out = plan.to_dict()
        out["applied"] = do_apply
        if not do_apply:
            out["ready_to_apply_moves"] = [
                {"src": act.source_id, "dst_dir": act.target_folder_id}
                for act in plan.actions
                if act.decision == "assign" and act.target_folder_id
            ]
        if applied is not None:
            out["transaction"] = {
                "transaction_id": applied.transaction_id,
                "moved_count": applied.moved_count,
                "skipped_review_count": applied.skipped_review_count,
                "skipped_open_set_count": applied.skipped_open_set_count,
                "journal_path": applied.journal_path,
            }
        ux_text = format_filing_plan_friendly(plan, items, target_root=target_root, applied=applied)
        if skipped_note:
            ux_text = f"{ux_text}\n{skipped_note}"
        out["ux_summary"] = ux_text
        out["skipped_media"] = skipped_media
        out["skipped_media_note"] = skipped_note
        out["media_report"] = media_report
        out["next_step_hint"] = (
            f"移動を完了しました。元に戻したい場合は undo_triage(journal_path='{journal_path}') を呼んでください。"
            if do_apply
            else "これは非破壊プレビュー（Dry-run）です。ユーザーへ提案を見せ、承認されたら apply=true で再実行してください。"
        )
        return out

    if name == "undo_triage":
        journal_path = Path(str(arguments.get("journal_path", ".sys1_undo_log.json"))).resolve()
        return undo_last_transaction(journal_path)

    if name == "apply_triage_moves":
        raw_moves = arguments.get("moves") or []
        moves = [
            {"src": str(m.get("src", "")), "dst_dir": str(m.get("dst_dir", ""))}
            for m in raw_moves
            if isinstance(m, dict)
        ]
        journal_path = Path(str(arguments.get("journal_path", ".sys1_undo_log.json"))).resolve()
        summary = apply_explicit_moves(moves, journal_path)
        return {
            "schema_version": "1.0",
            "task_type": "decision_filing_apply",
            "applied": True,
            "transaction_id": summary.transaction_id,
            "moved_count": summary.moved_count,
            "skipped_count": summary.skipped_count,
            "errors": summary.errors,
            "plan": [
                {"item_id": m["src"], "rank_or_folder": m["dst"], "status": "moved"}
                for m in summary.moves
            ],
            "ux_summary": (
                f"🚚 仕訳を適用しました（移動: {summary.moved_count} 件 / 復元コマンド: sys1-find undo）"
                if summary.moved_count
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
        items, media_report = load_directory_items_report(
            directory,
            recursive=recursive,
            max_files=max_files,
            include_media=arguments.get("include_media", "false"),
            capabilities=caps,
        )
        skipped_media = media_report["skipped_media"]
        skipped_note = format_skipped_media_note(skipped_media)
        if not items:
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
            stage3_escalation = str(arguments["stage3_escalation_mode"])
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
        plan = curator.curate(items, policy=policy)
        out = plan.to_dict()
        report = format_curation_plan_friendly(plan)
        if skipped_note:
            report = f"{report}\n{skipped_note}"
        out["friendly_report"] = report
        out["skipped_media"] = skipped_media
        out["skipped_media_note"] = skipped_note
        out["media_report"] = media_report
        return out

    if name == "suggest_criterion_questions":
        directory = Path(str(arguments["directory"])).resolve()
        raw_answers = arguments.get("answers") or []
        items = load_directory_items(directory, recursive=False, max_files=12)
        if len(items) < 2:
            return {
                "status": "error",
                "ux_summary": "基準を聞き出すには対象フォルダに 2 件以上のテキストファイルが必要です。",
            }

        hypotheses = list(DEFAULT_SORT_HYPOTHESES)
        elicitor = CriterionElicitor(client=client, stop_confidence=0.80, max_api_calls=60)
        entries = elicitor.generate_sort_question_entries(items, max_pairs=8)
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
