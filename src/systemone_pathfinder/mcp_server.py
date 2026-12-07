"""外部依存ゼロの組み込み MCP (Model Context Protocol) stdio サーバー。

Claude Code / Cursor / OpenCode / Antigravity 等の MCP クライアントから
`sys1-find mcp` として起動し、以下の 3 ツールを JSON-RPC 2.0 (stdio) で提供する:
- search_tree    : RAG レス階層木経路探索
- bisect_history : Markdown 履歴または Git コミット履歴に対する自然言語ベイズ二分探索
- health_check   : 現在のデシジョンモデルプロバイダ設定と疎通確認
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

from .binary_bayes import ProbabilisticBinarySearch
from .config import PathfinderConfig
from .providers import create_client
from .sprt import SPRTMonitor
from .tree_search import FileSystemTreeAdapter, Pathfinder

MCP_PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "systemone-pathfinder", "version": "0.2.0"}

TOOLS_SCHEMA: List[Dict[str, Any]] = [
    {
        "name": "search_tree",
        "description": (
            "Search an unindexed local directory or documentation tree without a Vector DB, "
            "using a calibrated System 1 decision model (-log(p) best-first search)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Natural-language search query."},
                "root": {"type": "string", "description": "Root directory path to search.", "default": "."},
                "top_k": {"type": "integer", "description": "Maximum targets to return.", "default": 1},
                "scoring_mode": {
                    "type": "string",
                    "enum": ["normalized", "noul_independent"],
                    "default": "normalized",
                },
                "use_sprt": {
                    "type": "boolean",
                    "description": "Enable conservative Beta-density SPRT early stopping.",
                    "default": False,
                },
            },
            "required": ["query"],
        },
    },
    {
        "name": "bisect_history",
        "description": (
            "Natural-language O(log N) Burnashev-Zigangirov Bayesian binary search over either "
            "a chronological Markdown file (split by '## ' headings) or a Git repository commit history."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Event or change point to locate."},
                "file_path": {
                    "type": "string",
                    "description": "Path to a chronological Markdown/text log file.",
                    "default": "",
                },
                "git_repo": {
                    "type": "string",
                    "description": "Path to a Git repository (used if file_path is empty).",
                    "default": "",
                },
                "max_commits": {
                    "type": "integer",
                    "description": "Maximum recent commits to inspect in git_repo.",
                    "default": 50,
                },
            },
            "required": ["query"],
        },
    },
    {
        "name": "health_check",
        "description": "Inspect active Decision Model provider configuration and check connectivity.",
        "inputSchema": {"type": "object", "properties": {}},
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
        return {
            "provider": cfg.provider,
            "endpoint": cfg.endpoint,
            "model": cfg.model,
            "healthy": bool(healthy),
        }

    if name == "search_tree":
        query = str(arguments["query"])
        root = Path(str(arguments.get("root", "."))).resolve()
        top_k = int(arguments.get("top_k", 1))
        scoring_mode = str(arguments.get("scoring_mode", "normalized"))
        use_sprt = bool(arguments.get("use_sprt", False))

        sprt = (
            SPRTMonitor(theta0=0.35, theta1=0.55, alpha=0.05, beta=0.10, mode="beta_density")
            if use_sprt
            else None
        )
        adapter = FileSystemTreeAdapter(root)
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
        return {
            "query": res.query,
            "provider": cfg.provider,
            "expansions": res.expansions,
            "leaf_checks": res.leaf_checks,
            "api_calls": res.api_calls,
            "total_latency_ms": round(res.total_latency_ms, 1),
            "stopped_by_sprt": res.stopped_by_sprt,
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

    if name == "bisect_history":
        query = str(arguments["query"])
        file_path = str(arguments.get("file_path", "")).strip()
        git_repo = str(arguments.get("git_repo", "")).strip()
        max_commits = int(arguments.get("max_commits", 50))

        if file_path:
            items, labels = load_markdown_sections(Path(file_path).resolve())
        elif git_repo:
            items, labels = load_git_commits(Path(git_repo).resolve(), max_commits=max_commits)
        else:
            raise ValueError("Either file_path or git_repo must be provided.")

        if not items:
            return {"query": query, "error": "No ordered entries found."}

        pbs = ProbabilisticBinarySearch(client=client, error_floor=0.08, stop_confidence=0.80, max_steps=16)
        res = pbs.search(query=query, items=items, labels=labels)
        return {
            "query": res.query,
            "provider": cfg.provider,
            "total_items": len(items),
            "best_index": res.best_index,
            "best_label": res.best_label,
            "confidence": round(res.confidence, 4),
            "steps": res.steps,
            "stopped_by_direct_hit": res.stopped_by_direct_hit,
            "total_latency_ms": round(res.total_latency_ms, 1),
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


def run_stdio_server(cfg: PathfinderConfig) -> int:
    """改行区切り JSON-RPC 2.0 over stdio で MCP サーバーを起動する。"""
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
