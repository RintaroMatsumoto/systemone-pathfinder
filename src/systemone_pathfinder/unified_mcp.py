"""System 1 統合 MCP stdio ゲートウェイ（v0.10.1、外部依存ゼロ）。

3 つに分かれていた MCP サーバー（``sys1-find mcp`` / ``sys1-memory mcp`` / ``sys1-gate mcp``）を
単一サーバー ``sys1 mcp`` として統合し、先頭に能力診断ツール ``sys1_capabilities`` を提供する。

プロファイル指定（``--profiles all`` または ``core,memory,gate`` の任意組合せ）により、
クライアントのツール数予算に合わせて必要なドメインだけを公開できる。
既存の個別 MCP サーバーは後方互換のためそのまま維持する。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .capabilities import build_capability_report
from .config import PathfinderConfig, load_stage3_config
from .mcp_protocol import (
    MCP_PROTOCOL_VERSION as MCP_PROTOCOL_VERSION,
    MCPInvalidParamsError,
    handle_mcp_jsonrpc_message,
    run_mcp_stdio_loop,
)
from .mcp_server import (
    TOOLS_SCHEMA as CORE_TOOLS_SCHEMA,
    execute_tool as execute_core_tool,
)
from .providers import create_client, create_stage3_client

SERVER_INFO = {"name": "systemone", "version": "0.10.1"}
ALL_PROFILES: Tuple[str, ...] = ("core", "memory", "gate")
SYSTEMONE_UI_RESOURCE_URI = "ui://systemone/app.html"
SYSTEMONE_UI_MIME_TYPE = "text/html;profile=mcp-app"
SYS1_UI_HTML_ENV = "SYS1_UI_HTML_PATH"
_PROFILE_CACHE: Dict[Tuple[str, ...], Tuple[List[Dict[str, Any]], Dict[str, str]]] = {}

CAPABILITIES_TOOL_SCHEMA: Dict[str, Any] = {
    "name": "sys1_capabilities",
    "description": (
        "Purpose: inspect the active System 1 Decider capabilities, Stage 3 hybrid config, local OCR and "
        "privacy readiness, loaded MCP profiles, and the 4-quadrant (Decider x Caller LLM) routing plan "
        "before choosing text vs. multimodal tools. "
        "Inputs: optional caller_modalities (e.g. ['text'] or ['text','image','pdf']) declaring what the "
        "calling agent can inspect directly, and optional check_health (default false; set true to ping endpoints). "
        "Outputs: JSON with decider capabilities, stage3_hybrid, environment, routing quadrant (Q1-Q4), "
        "recommended_gate_escalation_mode ('caller'|'internal'|'none'), tool_boundaries, and ux_summary. "
        "Constraints: read-only, zero side effects, never emits API keys or secrets; check_health=false makes "
        "no network calls. "
        "Errors: invalid caller_modalities entries are ignored safely; unexpected config errors return JSON-RPC -32000. "
        "Example: {\"caller_modalities\":[\"text\",\"image\",\"pdf\"],\"check_health\":false}."
    ),
    "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    "inputSchema": {
        "type": "object",
        "properties": {
            "caller_modalities": {
                "type": "array",
                "items": {"type": "string", "enum": ["text", "image", "pdf", "audio", "video"]},
                "description": "Modalities the calling LLM/VLM can inspect directly (default from server startup).",
            },
            "check_health": {
                "type": "boolean",
                "description": "If true, runs live health_check() against configured endpoints (default false).",
                "default": False,
            },
        },
    },
}


def parse_profiles(raw: str | Sequence[str]) -> Tuple[str, ...]:
    """プロファイル指定（'all' またはカンマ区切り）を正規化タプルへ変換する。"""
    if isinstance(raw, str):
        tokens = [t.strip().lower() for t in raw.split(",") if t.strip()]
    else:
        tokens = [str(t).strip().lower() for t in raw if str(t).strip()]
    if not tokens or "all" in tokens:
        return ALL_PROFILES
    out: List[str] = []
    for tok in tokens:
        if tok not in ALL_PROFILES:
            raise ValueError(f"Unsupported profile {tok!r}. Choose from: all, core, memory, gate")
        if tok not in out:
            out.append(tok)
    return tuple(out)


def _load_profile_modules(profiles: Sequence[str]) -> Tuple[List[Dict[str, Any]], Dict[str, str]]:
    """指定プロファイルのツールスキーマ一覧と tool_name -> profile 辞書を構築する（キャッシュ付き）。"""
    key = tuple(profiles)
    cached = _PROFILE_CACHE.get(key)
    if cached is not None:
        return cached

    tools: List[Dict[str, Any]] = [CAPABILITIES_TOOL_SCHEMA]
    dispatch: Dict[str, str] = {"sys1_capabilities": "common"}

    if "core" in profiles:
        for schema in CORE_TOOLS_SCHEMA:
            tools.append(schema)
            dispatch[str(schema["name"])] = "core"

    if "memory" in profiles:
        from systemone_memory.mcp_server import TOOLS_SCHEMA as MEMORY_TOOLS_SCHEMA

        for schema in MEMORY_TOOLS_SCHEMA:
            tools.append(schema)
            dispatch[str(schema["name"])] = "memory"

    if "gate" in profiles:
        from systemone_gate.mcp_server import TOOLS_SCHEMA as GATE_TOOLS_SCHEMA

        for schema in GATE_TOOLS_SCHEMA:
            tools.append(schema)
            dispatch[str(schema["name"])] = "gate"

    result = (tools, dispatch)
    _PROFILE_CACHE[key] = result
    return result


def resolve_ui_html_path(explicit_path: Optional[str | Path] = None) -> Optional[Path]:
    """MCP Apps UI HTML ファイルパスを解決する（未指定・不存在時は None）。"""
    raw = str(explicit_path).strip() if explicit_path is not None else os.getenv(SYS1_UI_HTML_ENV, "").strip()
    if not raw:
        return None
    candidate = Path(raw).expanduser().resolve()
    return candidate if candidate.is_file() else None


def get_unified_resources(ui_html_path: Optional[str | Path] = None) -> List[Dict[str, Any]]:
    """有効な MCP Apps UI リソース一覧を返す（UI 無効時は空リスト）。"""
    resolved = resolve_ui_html_path(ui_html_path)
    if resolved is None:
        return []
    return [
        {
            "uri": SYSTEMONE_UI_RESOURCE_URI,
            "name": "System 1 Interactive Console",
            "description": (
                "Interactive MCP App UI for System 1 4-quadrant diagnostics, file triage preview & 0-call approval/undo, "
                "sleep-memory 4-category dashboard, and multimodal approval gatekeeper."
            ),
            "mimeType": SYSTEMONE_UI_MIME_TYPE,
            "_meta": {
                "ui": {"prefersBorder": False},
                "com.google.antigravity/ui": {"scrollable": True},
            },
        }
    ]


def read_unified_resource(uri: str, ui_html_path: Optional[str | Path] = None) -> Optional[Dict[str, Any]]:
    """指定 URI の MCP Apps UI HTML リソース本文を読み込んで返す。"""
    if uri != SYSTEMONE_UI_RESOURCE_URI:
        return None
    resolved = resolve_ui_html_path(ui_html_path)
    if resolved is None:
        return None
    return {
        "uri": SYSTEMONE_UI_RESOURCE_URI,
        "mimeType": SYSTEMONE_UI_MIME_TYPE,
        "text": resolved.read_text(encoding="utf-8"),
    }


def _attach_ui_meta(schema: Dict[str, Any]) -> Dict[str, Any]:
    """ツールスキーマへ MCP Apps UI メタデータを非破壊で付与する。"""
    copied = dict(schema)
    meta = dict(copied.get("_meta") or {})
    meta["ui"] = {"resourceUri": SYSTEMONE_UI_RESOURCE_URI}
    if copied.get("name") == "sys1_capabilities":
        meta["com.google.antigravity/ui"] = {
            "entrypoints": [
                {"type": "aux_pane", "title": "System 1 Console"},
                {"type": "global", "title": "System 1 Console"},
            ]
        }
    copied["_meta"] = meta
    return copied


def get_unified_tools_schema(
    profiles: Sequence[str] = ALL_PROFILES,
    *,
    ui_enabled: bool = False,
) -> List[Dict[str, Any]]:
    """統合 MCP サーバーが公開するツールスキーマ一覧を返す。"""
    tools, _ = _load_profile_modules(profiles)
    if not ui_enabled:
        return tools
    return [_attach_ui_meta(schema) for schema in tools]


def execute_unified_tool(
    name: str,
    arguments: Dict[str, Any],
    cfg: PathfinderConfig,
    *,
    profiles: Sequence[str] = ALL_PROFILES,
    default_caller_modalities: Sequence[str] = ("text",),
) -> Dict[str, Any]:
    """統合 MCP ツール名を受け取り、対応ドメインへディスパッチして結果を返す。"""
    _, dispatch = _load_profile_modules(profiles)
    target = dispatch.get(name)
    if target is None:
        raise MCPInvalidParamsError(f"Unknown or unloaded tool: {name} (loaded profiles: {list(profiles)})")

    if target == "common":
        raw_mods = arguments.get("caller_modalities")
        if isinstance(raw_mods, list) and raw_mods:
            caller_mods: Tuple[str, ...] = tuple(str(m).strip().lower() for m in raw_mods if str(m).strip())
        else:
            caller_mods = tuple(default_caller_modalities) or ("text",)
        do_health = bool(arguments.get("check_health", False))
        stage3_cfg = load_stage3_config()
        healthy: Optional[bool] = None
        stage3_healthy: Optional[bool] = None
        if do_health:
            main_client = create_client(cfg)
            hc_fn = getattr(main_client, "health_check", None)
            healthy = bool(hc_fn()) if callable(hc_fn) else True
            if stage3_cfg is not None:
                s3_client = create_stage3_client(stage3_cfg)
                if s3_client is not None:
                    s3_hc = getattr(s3_client, "health_check", None)
                    stage3_healthy = bool(s3_hc()) if callable(s3_hc) else True
        return build_capability_report(
            cfg,
            stage3_cfg=stage3_cfg,
            caller_modalities=caller_mods,
            healthy=healthy,
            stage3_healthy=stage3_healthy,
            loaded_profiles=profiles,
        )

    if target == "core":
        return execute_core_tool(name, arguments, cfg)

    if target == "memory":
        from systemone_memory.mcp_server import execute_tool as execute_memory_tool

        return execute_memory_tool(name, arguments, cfg=cfg)

    if target == "gate":
        from systemone_gate.mcp_server import execute_tool as execute_gate_tool

        return execute_gate_tool(name, arguments, cfg=cfg)

    raise ValueError(f"Unknown dispatch target: {target}")


def handle_unified_jsonrpc_message(
    msg: Any,
    cfg: PathfinderConfig,
    *,
    profiles: Sequence[str] = ALL_PROFILES,
    default_caller_modalities: Sequence[str] = ("text",),
    ui_html_path: Optional[str | Path] = None,
) -> Optional[Dict[str, Any]]:
    """単一の JSON-RPC 2.0 メッセージを処理する（通知時は None）。"""
    resolved_ui = resolve_ui_html_path(ui_html_path)
    ui_enabled = resolved_ui is not None
    return handle_mcp_jsonrpc_message(
        msg,
        server_info=SERVER_INFO,
        get_tools=lambda: get_unified_tools_schema(profiles, ui_enabled=ui_enabled),
        execute_tool=lambda tool_name, tool_args: execute_unified_tool(
            tool_name,
            tool_args,
            cfg,
            profiles=profiles,
            default_caller_modalities=default_caller_modalities,
        ),
        get_resources=(lambda: get_unified_resources(resolved_ui)) if ui_enabled else None,
        read_resource=(lambda uri: read_unified_resource(uri, resolved_ui)) if ui_enabled else None,
    )


def run_unified_stdio_server(
    cfg: PathfinderConfig,
    *,
    profiles: Sequence[str] = ALL_PROFILES,
    default_caller_modalities: Sequence[str] = ("text",),
    ui_html_path: Optional[str | Path] = None,
) -> int:
    """統合 MCP stdio サーバーを起動する（UTF-8 固定・異常入力でも無停止）。"""
    return run_mcp_stdio_loop(
        lambda msg: handle_unified_jsonrpc_message(
            msg,
            cfg,
            profiles=profiles,
            default_caller_modalities=default_caller_modalities,
            ui_html_path=ui_html_path,
        )
    )
