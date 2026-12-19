# -*- coding: utf-8 -*-
"""Plan-Bound 単回使用トークン（v0.8.1）の純粋モジュール。

外部依存ゼロ（Python 3.10+ 標準ライブラリのみ）で、以下だけを担当する：

- プレビュー計画の canonical 指紋（``approved_ready_moves`` /
  ``ambiguous_allowed_targets``）を束ねた HMAC-SHA256 署名トークンの発行
- 署名・ストア照合・TTL・単回消費の検証
- 監査用 ``plan_hash`` の計算

ファイルの指紋計算や TOCTOU 再検証は ``ux_ops`` 側の責務であり、本モジュールは
I/O を行わない（環境変数の読み取りと時刻取得のみ）。

誠実性ルール：
本モジュールが保証するのは Plan Integrity / Anti-Substitution / Anti-Replay /
TTL である。人間承認の暗号学的証明（ホスト側 MCP Elicitation / 承認 UI）や、
シェル経由のファイル操作の物理的阻止（OS 権限分離・スナップショット）は責務外。
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Optional, Sequence

PLAN_TOKEN_VERSION = "1"
PLAN_TOKEN_PREFIX = "s1pt1"
PLAN_TOKEN_TTL_ENV = "SYS1_PLAN_TOKEN_TTL_SEC"
UNPREVIEWED_APPLY_ENV = "SYS1_ALLOW_UNPREVIEWED_APPLY"
DEFAULT_PLAN_TOKEN_TTL_SEC = 900.0
_PLAN_TOKEN_STORE_GRACE_SEC = 86400.0

TOKEN_REQUIRED = "TOKEN_REQUIRED"
TOKEN_INVALID = "TOKEN_INVALID"
TOKEN_EXPIRED = "TOKEN_EXPIRED"
TOKEN_REUSED = "TOKEN_REUSED"
PLAN_MISMATCH = "PLAN_MISMATCH"
TOCTOU_MODIFIED = "TOCTOU_MODIFIED"
DESTINATION_INVALID = "DESTINATION_INVALID"
UNPREVIEWED_APPLY_DISABLED = "UNPREVIEWED_APPLY_DISABLED"


class PlanTokenError(Exception):
    """Plan-Bound トークン契約の失敗を表す構造化例外。"""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        details: Optional[Mapping[str, Any]] = None,
    ) -> None:
        self.code = code
        self.message = message
        self.details: Dict[str, Any] = dict(details or {})
        super().__init__(f"{code}: {message}")

    def to_dict(self) -> Dict[str, Any]:
        """JSON シリアライズ可能なエラー辞書を返す。"""
        return {
            "error_code": self.code,
            "error": self.message,
            "details": dict(self.details),
        }


@dataclass(frozen=True)
class IssuedPlanToken:
    """発行済みトークンの公開メタデータ（秘密鍵・nonce 内部値は含めない）。"""

    token: str
    plan_id: str
    plan_hash: str
    issued_at_utc: str
    expires_at_utc: str
    ttl_sec: float

    def to_dict(self) -> Dict[str, Any]:
        """API 応答へ埋め込む辞書を返す。"""
        return {
            "plan_token": self.token,
            "plan_id": self.plan_id,
            "plan_hash": self.plan_hash,
            "issued_at_utc": self.issued_at_utc,
            "plan_expires_at_utc": self.expires_at_utc,
        }


@dataclass(frozen=True)
class PlanTokenPayload:
    """検証済みトークンから復元した計画ペイロード。"""

    plan_id: str
    nonce: str
    plan_hash: str
    issued_at_utc: str
    expires_at_utc: str
    issued_at_epoch: float
    expires_at_epoch: float
    ttl_sec: float
    approved_ready_moves: List[Dict[str, Any]]
    ambiguous_allowed_targets: List[Dict[str, Any]]

    def to_dict(self) -> Dict[str, Any]:
        """デバッグ・監査向けの辞書表現を返す。"""
        return {
            "plan_id": self.plan_id,
            "nonce": self.nonce,
            "plan_hash": self.plan_hash,
            "issued_at_utc": self.issued_at_utc,
            "expires_at_utc": self.expires_at_utc,
            "issued_at_epoch": self.issued_at_epoch,
            "expires_at_epoch": self.expires_at_epoch,
            "ttl_sec": self.ttl_sec,
            "approved_ready_moves": [dict(m) for m in self.approved_ready_moves],
            "ambiguous_allowed_targets": [dict(m) for m in self.ambiguous_allowed_targets],
        }


@dataclass
class _TokenRecord:
    plan_id: str
    plan_hash: str
    expires_at_epoch: float
    token_digest: str
    consumed_at_epoch: Optional[float] = None


# プロセス内秘密鍵（32 バイト）。永続化・出力・ログ出力は一切しない。
_SECRET_KEY: bytes = secrets.token_bytes(32)
_STORE_LOCK = threading.Lock()
_ISSUED: Dict[str, _TokenRecord] = {}


def canonical_json(obj: Any) -> str:
    """canonical JSON 文字列（ソート済みキー・空白なし・NaN 禁止）を返す。"""
    return json.dumps(
        obj,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def compute_plan_hash(payload: Mapping[str, Any]) -> str:
    """PlanPayload の canonical JSON に対する SHA-256（16 進 64 文字）を返す。"""
    body = {k: v for k, v in payload.items() if k != "plan_hash"}
    return hashlib.sha256(canonical_json(body).encode("utf-8")).hexdigest()


def read_plan_token_ttl_sec() -> float:
    """環境変数 ``SYS1_PLAN_TOKEN_TTL_SEC`` から TTL 秒を読む（既定 900 秒）。"""
    raw = os.getenv(PLAN_TOKEN_TTL_ENV, "").strip()
    if not raw:
        return DEFAULT_PLAN_TOKEN_TTL_SEC
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError(
            f"{PLAN_TOKEN_TTL_ENV} must be a non-negative number, got {raw!r}"
        ) from exc
    if value < 0.0 or value != value or value == float("inf"):
        raise ValueError(
            f"{PLAN_TOKEN_TTL_ENV} must be a finite non-negative number, got {raw!r}"
        )
    return value


def is_unpreviewed_apply_enabled() -> bool:
    """明示オプトイン ``SYS1_ALLOW_UNPREVIEWED_APPLY=1`` が有効かを返す。"""
    return os.getenv(UNPREVIEWED_APPLY_ENV, "").strip() == "1"


def _format_utc(epoch: float) -> str:
    """epoch 秒を ISO 8601 UTC（``...Z``）へ整形する。"""
    return datetime.fromtimestamp(epoch, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _b64url_encode(raw: bytes) -> str:
    """パディングなし base64url 文字列へ変換する。"""
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(text: str) -> bytes:
    """パディングなし base64url 文字列をバイト列へ復元する。"""
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode((text + pad).encode("ascii"))


def _normalize_move_records(moves: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """指紋レコード列を JSON 互換の辞書列へコピーする。"""
    out: List[Dict[str, Any]] = []
    for idx, move in enumerate(moves):
        if not isinstance(move, Mapping):
            raise ValueError(f"move record #{idx} must be a mapping")
        copied = dict(move)
        try:
            canonical_json(copied)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"move record #{idx} is not JSON serializable: {exc}") from exc
        out.append(copied)
    return out


def _prune_store_locked(now_epoch: float) -> None:
    """期限切れから十分時間が経った監査レコードだけを機会的に削除する。"""
    stale = [
        nonce
        for nonce, rec in _ISSUED.items()
        if rec.expires_at_epoch + _PLAN_TOKEN_STORE_GRACE_SEC < now_epoch
    ]
    for nonce in stale:
        _ISSUED.pop(nonce, None)


def issue_plan_token(
    *,
    approved_ready_moves: Sequence[Mapping[str, Any]],
    ambiguous_allowed_targets: Sequence[Mapping[str, Any]],
    ttl_sec: Optional[float] = None,
    now: Optional[float] = None,
) -> IssuedPlanToken:
    """プレビュー指紋集合を束縛した HMAC-SHA256 署名トークンを発行する。

    Args:
        approved_ready_moves: そのまま適用を許可する ``assign`` 候補の指紋列。
        ambiguous_allowed_targets: 曖昧候補として提示した上位フォルダ群の
            ``(src, dst_dir)`` 指紋列（この範囲内のみ追加許可）。
        ttl_sec: TTL 秒（未指定時は環境変数または既定 900 秒）。
        now: 発行時刻の epoch 秒（テスト用・未指定時は現在時刻）。

    Returns:
        IssuedPlanToken。

    Raises:
        ValueError: TTL が負・不正、または指紋レコードが不正な場合。
    """
    now_epoch = time.time() if now is None else float(now)
    effective_ttl = read_plan_token_ttl_sec() if ttl_sec is None else float(ttl_sec)
    if effective_ttl < 0.0 or effective_ttl != effective_ttl or effective_ttl == float("inf"):
        raise ValueError(f"ttl_sec must be a finite non-negative number, got {ttl_sec!r}")
    expires_epoch = now_epoch + effective_ttl
    ready = _normalize_move_records(approved_ready_moves)
    ambiguous = _normalize_move_records(ambiguous_allowed_targets)

    plan_id = f"pln_{secrets.token_hex(12)}"
    nonce = secrets.token_hex(16)  # 128-bit
    payload: Dict[str, Any] = {
        "version": PLAN_TOKEN_VERSION,
        "plan_id": plan_id,
        "nonce": nonce,
        "issued_at_utc": _format_utc(now_epoch),
        "expires_at_utc": _format_utc(expires_epoch),
        "issued_at_epoch": now_epoch,
        "expires_at_epoch": expires_epoch,
        "ttl_sec": effective_ttl,
        "approved_ready_moves": ready,
        "ambiguous_allowed_targets": ambiguous,
    }
    plan_hash = compute_plan_hash(payload)
    payload_bytes = canonical_json(payload).encode("utf-8")
    payload_b64 = _b64url_encode(payload_bytes)
    signing_input = f"{PLAN_TOKEN_PREFIX}.{payload_b64}".encode("ascii")
    signature = hmac.new(_SECRET_KEY, signing_input, hashlib.sha256).digest()
    token = f"{PLAN_TOKEN_PREFIX}.{payload_b64}.{_b64url_encode(signature)}"
    token_digest = hashlib.sha256(token.encode("utf-8")).hexdigest()

    record = _TokenRecord(
        plan_id=plan_id,
        plan_hash=plan_hash,
        expires_at_epoch=expires_epoch,
        token_digest=token_digest,
    )
    with _STORE_LOCK:
        _prune_store_locked(now_epoch)
        _ISSUED[nonce] = record

    return IssuedPlanToken(
        token=token,
        plan_id=plan_id,
        plan_hash=plan_hash,
        issued_at_utc=payload["issued_at_utc"],
        expires_at_utc=payload["expires_at_utc"],
        ttl_sec=effective_ttl,
    )


def _decode_verified_payload(token: Any) -> Dict[str, Any]:
    """署名を検証してデコード済み payload を返す（失敗は TOKEN_INVALID）。"""
    if not isinstance(token, str) or not token.strip():
        raise PlanTokenError(TOKEN_REQUIRED, "plan_token is required.")
    parts = token.split(".")
    if len(parts) != 3 or parts[0] != PLAN_TOKEN_PREFIX:
        raise PlanTokenError(TOKEN_INVALID, "Malformed plan_token.")
    _prefix, payload_part, sig_part = parts
    try:
        payload_bytes = _b64url_decode(payload_part)
        provided_sig = _b64url_decode(sig_part)
    except (binascii.Error, ValueError, UnicodeEncodeError) as exc:
        raise PlanTokenError(TOKEN_INVALID, "Malformed plan_token encoding.") from exc
    signing_input = f"{PLAN_TOKEN_PREFIX}.{payload_part}".encode("ascii")
    expected_sig = hmac.new(_SECRET_KEY, signing_input, hashlib.sha256).digest()
    if not hmac.compare_digest(provided_sig, expected_sig):
        raise PlanTokenError(TOKEN_INVALID, "plan_token signature mismatch.")
    try:
        decoded = json.loads(payload_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PlanTokenError(TOKEN_INVALID, "Malformed plan_token payload.") from exc
    if not isinstance(decoded, dict):
        raise PlanTokenError(TOKEN_INVALID, "plan_token payload must be an object.")
    required = {
        "version",
        "plan_id",
        "nonce",
        "issued_at_utc",
        "expires_at_utc",
        "issued_at_epoch",
        "expires_at_epoch",
        "ttl_sec",
        "approved_ready_moves",
        "ambiguous_allowed_targets",
    }
    if not required.issubset(decoded.keys()):
        raise PlanTokenError(TOKEN_INVALID, "plan_token payload is missing required fields.")
    if decoded.get("version") != PLAN_TOKEN_VERSION:
        raise PlanTokenError(TOKEN_INVALID, "Unsupported plan_token version.")
    if not isinstance(decoded.get("approved_ready_moves"), list) or not isinstance(
        decoded.get("ambiguous_allowed_targets"), list
    ):
        raise PlanTokenError(TOKEN_INVALID, "plan_token move collections must be lists.")
    if not isinstance(decoded.get("nonce"), str) or not isinstance(decoded.get("plan_id"), str):
        raise PlanTokenError(TOKEN_INVALID, "plan_token identifiers are invalid.")
    return decoded


def _lookup_and_check(
    token: str,
    *,
    now_epoch: float,
) -> tuple[Dict[str, Any], _TokenRecord]:
    """署名・ストア・期限・未消費を検証して payload とレコードを返す。"""
    decoded = _decode_verified_payload(token)
    nonce = str(decoded["nonce"])
    token_digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    with _STORE_LOCK:
        record = _ISSUED.get(nonce)
        if record is None:
            raise PlanTokenError(TOKEN_INVALID, "Unknown or unissued plan_token.")
        if not hmac.compare_digest(record.token_digest, token_digest):
            raise PlanTokenError(TOKEN_INVALID, "plan_token does not match the issued token.")
        if str(decoded["plan_id"]) != record.plan_id:
            raise PlanTokenError(TOKEN_INVALID, "plan_token plan_id mismatch.")
        computed_hash = compute_plan_hash(decoded)
        if not hmac.compare_digest(computed_hash, record.plan_hash):
            raise PlanTokenError(TOKEN_INVALID, "plan_token plan_hash mismatch.")
        if now_epoch >= float(record.expires_at_epoch):
            raise PlanTokenError(
                TOKEN_EXPIRED,
                "plan_token has expired; run triage_files(apply=false) again for a new preview.",
            )
        if record.consumed_at_epoch is not None:
            raise PlanTokenError(
                TOKEN_REUSED,
                "plan_token has already been used; preview again for a new single-use token.",
            )
    return decoded, record


def _payload_from_dict(decoded: Mapping[str, Any]) -> PlanTokenPayload:
    """デコード済み辞書を PlanTokenPayload へ変換する。"""
    return PlanTokenPayload(
        plan_id=str(decoded["plan_id"]),
        nonce=str(decoded["nonce"]),
        plan_hash=compute_plan_hash(decoded),
        issued_at_utc=str(decoded["issued_at_utc"]),
        expires_at_utc=str(decoded["expires_at_utc"]),
        issued_at_epoch=float(decoded["issued_at_epoch"]),
        expires_at_epoch=float(decoded["expires_at_epoch"]),
        ttl_sec=float(decoded["ttl_sec"]),
        approved_ready_moves=[dict(m) for m in decoded["approved_ready_moves"] if isinstance(m, dict)],
        ambiguous_allowed_targets=[
            dict(m) for m in decoded["ambiguous_allowed_targets"] if isinstance(m, dict)
        ],
    )


def verify_plan_token(token: Any, *, now: Optional[float] = None) -> PlanTokenPayload:
    """トークンを検証（未消費のまま）し、ペイロードを返す。

    Raises:
        PlanTokenError: TOKEN_REQUIRED / TOKEN_INVALID / TOKEN_EXPIRED / TOKEN_REUSED。
    """
    if not isinstance(token, str) or not token.strip():
        raise PlanTokenError(TOKEN_REQUIRED, "plan_token is required.")
    now_epoch = time.time() if now is None else float(now)
    decoded, _record = _lookup_and_check(token, now_epoch=now_epoch)
    return _payload_from_dict(decoded)


def consume_plan_token(token: Any, *, now: Optional[float] = None) -> PlanTokenPayload:
    """トークンを原子的に単回消費し、ペイロードを返す。

    検証から消費までを同一ロック内で再確認するため、並行適用でも 2 回成功しない。

    Raises:
        PlanTokenError: TOKEN_REQUIRED / TOKEN_INVALID / TOKEN_EXPIRED / TOKEN_REUSED。
    """
    if not isinstance(token, str) or not token.strip():
        raise PlanTokenError(TOKEN_REQUIRED, "plan_token is required.")
    now_epoch = time.time() if now is None else float(now)
    decoded = _decode_verified_payload(token)
    nonce = str(decoded["nonce"])
    token_digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    with _STORE_LOCK:
        record = _ISSUED.get(nonce)
        if record is None:
            raise PlanTokenError(TOKEN_INVALID, "Unknown or unissued plan_token.")
        if not hmac.compare_digest(record.token_digest, token_digest):
            raise PlanTokenError(TOKEN_INVALID, "plan_token does not match the issued token.")
        if str(decoded["plan_id"]) != record.plan_id:
            raise PlanTokenError(TOKEN_INVALID, "plan_token plan_id mismatch.")
        if not hmac.compare_digest(compute_plan_hash(decoded), record.plan_hash):
            raise PlanTokenError(TOKEN_INVALID, "plan_token plan_hash mismatch.")
        if now_epoch >= float(record.expires_at_epoch):
            raise PlanTokenError(
                TOKEN_EXPIRED,
                "plan_token has expired; run triage_files(apply=false) again for a new preview.",
            )
        if record.consumed_at_epoch is not None:
            raise PlanTokenError(
                TOKEN_REUSED,
                "plan_token has already been used; preview again for a new single-use token.",
            )
        record.consumed_at_epoch = now_epoch
    return _payload_from_dict(decoded)


def reset_plan_token_store() -> None:
    """テスト用: 発行済みトークンストアを空にする（秘密鍵は変更しない）。"""
    with _STORE_LOCK:
        _ISSUED.clear()


__all__ = [
    "DEFAULT_PLAN_TOKEN_TTL_SEC",
    "DESTINATION_INVALID",
    "IssuedPlanToken",
    "PLAN_MISMATCH",
    "PLAN_TOKEN_TTL_ENV",
    "PlanTokenError",
    "PlanTokenPayload",
    "TOCTOU_MODIFIED",
    "TOKEN_EXPIRED",
    "TOKEN_INVALID",
    "TOKEN_REQUIRED",
    "TOKEN_REUSED",
    "UNPREVIEWED_APPLY_DISABLED",
    "UNPREVIEWED_APPLY_ENV",
    "canonical_json",
    "compute_plan_hash",
    "consume_plan_token",
    "is_unpreviewed_apply_enabled",
    "issue_plan_token",
    "read_plan_token_ttl_sec",
    "reset_plan_token_store",
    "verify_plan_token",
]
