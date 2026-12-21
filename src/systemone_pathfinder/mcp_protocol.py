# -*- coding: utf-8 -*-
"""共通 MCP (Model Context Protocol) JSON-RPC 2.0 stdio プロトコル基盤（v0.10.1・stdlib のみ）。

4 つの MCP サーバー（``sys1 mcp`` / ``sys1-find mcp`` / ``sys1-memory mcp`` / ``sys1-gate mcp``）で
重複していた JSON-RPC 2.0 処理と stdio ループを一元化し、以下を全サーバーで保証する：

- 非 dict JSON（``[]`` / ``null`` / 数値等）や破損 JSON を受けてもプロセスがクラッシュしない
- 通知（``id`` なし / ``notifications/*``）へ誤ってエラー応答を返さない
- ``initialize`` の ``protocolVersion`` をネゴシエーション（``2025-06-18`` / ``2025-03-26`` / ``2024-11-05``）
- ``tools/call`` の正常応答に ``content``・``structuredContent``・``isError`` を統一付与
- 未知ツール・引数型不正は JSON-RPC ``-32602``、ツール業務エラーは MCP 仕様準拠の
  ``result.isError=True`` + 構造化 ``ux_summary`` で返却し、エージェントが自己修復可能にする
"""

from __future__ import annotations

import json
import sys
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

MCP_PROTOCOL_VERSION = "2024-11-05"
SUPPORTED_PROTOCOL_VERSIONS: Tuple[str, ...] = ("2025-06-18", "2025-03-26", "2024-11-05")


class MCPInvalidParamsError(ValueError):
    """未知ツール・未ロードプロファイル・引数型不正など JSON-RPC -32602 相当の例外。"""


def require_arg(arguments: Mapping[str, Any], key: str) -> Any:
    """必須ツール引数を取り出し、欠落・空文字時は MCPInvalidParamsError を送出する。"""
    if key not in arguments or arguments[key] is None:
        raise MCPInvalidParamsError(f"Missing required argument: {key}")
    val = arguments[key]
    if isinstance(val, str) and not val.strip():
        raise MCPInvalidParamsError(f"Required argument '{key}' must be non-empty.")
    return val


def negotiate_protocol_version(params: Mapping[str, Any]) -> str:
    """クライアント要求の protocolVersion をサポート範囲内でネゴシエーションする。"""
    requested = params.get("protocolVersion")
    if not isinstance(requested, str) or not requested.strip():
        return MCP_PROTOCOL_VERSION
    cleaned = requested.strip()
    if cleaned in SUPPORTED_PROTOCOL_VERSIONS:
        return cleaned
    return SUPPORTED_PROTOCOL_VERSIONS[0]


def force_utf8_stdio() -> None:
    """MCP (JSON-RPC over stdio) は UTF-8 固定のため、OS のコードページを無視する。

    Windows の cp932 コンソールでも日本語・絵文字の読み書きでクラッシュしない。
    ``reconfigure`` を持たないストリーム（テスト用 ``io.StringIO`` 等）は安全にスキップする。
    """
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (ValueError, OSError):
            pass


def build_tool_call_result(tool_out: Any) -> Dict[str, Any]:
    """ツール戻り値を MCP ``tools/call`` 応答（content + structuredContent + isError）へ整形する。"""
    is_err = (
        isinstance(tool_out, dict)
        and tool_out.get("ok") is False
        and bool(tool_out.get("error_code") or tool_out.get("error"))
    )
    res: Dict[str, Any] = {
        "content": [
            {
                "type": "text",
                "text": json.dumps(tool_out, ensure_ascii=False, indent=2),
            }
        ],
        "isError": is_err,
    }
    if isinstance(tool_out, dict):
        res["structuredContent"] = tool_out
    return res


def build_tool_execution_error_result(tool_name: str, exc: Exception) -> Dict[str, Any]:
    """ツール実行中の業務例外を MCP 仕様準拠の ``isError=True`` 構造化結果へ変換する。"""
    msg = str(exc) or type(exc).__name__
    err_payload: Dict[str, Any] = {
        "ok": False,
        "tool": tool_name,
        "error_type": type(exc).__name__,
        "error": msg,
        "ux_summary": f"⚠️ {tool_name} を実行できませんでした: {msg}",
        "next_step_hint": "指定したパス・引数・接続設定を確認してから再試行してください。",
    }
    return {
        "content": [
            {
                "type": "text",
                "text": json.dumps(err_payload, ensure_ascii=False, indent=2),
            }
        ],
        "structuredContent": err_payload,
        "isError": True,
    }


def handle_mcp_jsonrpc_message(
    msg: Any,
    *,
    server_info: Mapping[str, Any],
    get_tools: Callable[[], List[Dict[str, Any]]],
    execute_tool: Callable[[str, Dict[str, Any]], Any],
    get_resources: Optional[Callable[[], List[Dict[str, Any]]]] = None,
    read_resource: Optional[Callable[[str], Optional[Dict[str, Any]]]] = None,
) -> Optional[Dict[str, Any]]:
    """単一の JSON-RPC 2.0 メッセージを安全に処理する（通知時は None）。"""
    if not isinstance(msg, dict):
        return {
            "jsonrpc": "2.0",
            "id": None,
            "error": {
                "code": -32600,
                "message": "Invalid Request: JSON-RPC message must be a JSON object.",
            },
        }

    method = msg.get("method")
    req_id = msg.get("id")
    has_id = "id" in msg and req_id is not None

    # JSON-RPC 2.0 通知（notifications/* または id 無しメッセージ）へは決して応答しない
    if isinstance(method, str) and method.startswith("notifications/"):
        return None
    if not has_id:
        if isinstance(method, str) and method:
            return None
        return {
            "jsonrpc": "2.0",
            "id": None,
            "error": {"code": -32600, "message": "Invalid Request: missing method."},
        }

    if not isinstance(method, str) or not method.strip():
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32600, "message": "Invalid Request: method must be a non-empty string."},
        }

    raw_params = msg.get("params")
    if raw_params is None:
        params: Dict[str, Any] = {}
    elif isinstance(raw_params, dict):
        params = raw_params
    else:
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32602, "message": "Invalid params: params must be a JSON object."},
        }

    if method == "initialize":
        proto = negotiate_protocol_version(params)
        caps: Dict[str, Any] = {"tools": {"listChanged": False}}
        if get_resources is not None and get_resources():
            caps["resources"] = {"listChanged": False}
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": proto,
                "capabilities": caps,
                "serverInfo": dict(server_info),
            },
        }

    if method == "tools/list":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"tools": get_tools()},
        }

    if method == "resources/list":
        res_list = get_resources() if get_resources is not None else []
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"resources": res_list},
        }

    if method == "resources/read":
        uri = params.get("uri")
        if not isinstance(uri, str) or not uri.strip():
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": "Invalid params: resources/read requires a non-empty string 'uri'."},
            }
        content_item = read_resource(uri.strip()) if read_resource is not None else None
        if content_item is None:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32002, "message": f"Resource not found: {uri}"},
            }
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"contents": [content_item]},
        }

    if method == "tools/call":
        tool_name = params.get("name")
        if not isinstance(tool_name, str) or not tool_name.strip():
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": "Invalid params: tools/call requires a non-empty string 'name'."},
            }
        raw_args = params.get("arguments")
        if raw_args is None:
            tool_args: Dict[str, Any] = {}
        elif isinstance(raw_args, dict):
            tool_args = raw_args
        else:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": "Invalid params: 'arguments' must be a JSON object."},
            }
        try:
            tool_out = execute_tool(tool_name, tool_args)
        except MCPInvalidParamsError as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": str(exc)},
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": build_tool_execution_error_result(tool_name, exc),
            }
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": build_tool_call_result(tool_out),
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def run_mcp_stdio_loop(
    handler: Callable[[Any], Optional[Dict[str, Any]]],
) -> int:
    """改行区切り JSON-RPC 2.0 over stdio ループを実行する（異常入力でも停止しない）。"""
    force_utf8_stdio()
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

        try:
            resp = handler(msg)
        except Exception as exc:  # noqa: BLE001
            req_id = msg.get("id") if isinstance(msg, dict) else None
            resp = {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32603, "message": f"Internal error: {type(exc).__name__}: {exc}"},
            }

        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()
    return 0
