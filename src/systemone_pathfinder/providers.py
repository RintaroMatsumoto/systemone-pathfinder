"""ローカル／クラウド デシジョンモデル連携プロバイダモジュール（ネイティブ System 1 専用）。

対応プロバイダ:
- systemone : ローカル Strands Decider v2 / Laya、クラウド Jev、OpenCode Go（/v1/systemone 互換）
- gemini    : Google Gemini Decisions API（`v1beta/decisions`, `gemini-decision-1/2`, 外部依存ゼロ）
- mock      : オフライン検証・CI 用モック

Paper 4 マルチモーダル拡張:
- ``GeminiDecisionClient`` は Google Direct のフラット content blocks
  （text / image / document / audio / video）を扱い、``input_tokens_by_modality`` を保存する。
- 画像・PDF を含む呼び出しでは合計 input_tokens 下限とモダリティ内訳を検証し、
  欠落時は ``MediaTokenAssertionError`` で停止する。
"""

from __future__ import annotations

import base64
import json
import logging
import re
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional

from .client import (
    DEFAULT_MEDIA_TOKEN_MIN,
    DecisionClient,
    MediaTokenAssertionError,
    MockDecisionClient,
    StateInput,
    SystemOneHttpClient,
    SystemOneResponse,
    content_kinds,
    normalize_state_parts,
)
from .config import PathfinderConfig

logger = logging.getLogger(__name__)


def _parse_retry_delay_sec(err_body: str, attempt: int) -> float:
    """エラーメッセージ中の retry in Xs を抽出し、無ければ指数バックオフを返す。"""
    m = re.search(r"retry\s+in\s+(\d+(?:\.\d+)?)s", err_body, re.IGNORECASE)
    if m:
        return min(70.0, float(m.group(1)) + 1.5)
    return min(64.0, float(2 ** (attempt + 1)))


def _parse_modality_map(raw: Any) -> Dict[str, int]:
    """``input_tokens_by_modality`` を ``modality -> tokens`` 辞書へ正規化する。"""
    if isinstance(raw, dict):
        out: Dict[str, int] = {}
        for key, value in raw.items():
            try:
                out[str(key)] = int(value)
            except (TypeError, ValueError):
                out[str(key)] = 0
        return out
    if isinstance(raw, list):
        out = {}
        for item in raw:
            if not isinstance(item, dict):
                continue
            modality = item.get("modality") or item.get("type") or item.get("name")
            if not modality:
                continue
            tokens = item.get("tokens", item.get("count", item.get("token_count", 0)))
            if tokens is None:
                out[str(modality)] = 0
                continue
            try:
                out[str(modality)] = int(tokens)
            except (TypeError, ValueError):
                out[str(modality)] = 0
        return out
    return {}


class GeminiDecisionClient:
    """Google Gemini Decisions API (`v1beta/decisions`) クライアント（外部依存ゼロ）。

    テキスト生成を行わず（total_output_tokens = 0）、/v1/systemone 互換の
    較正済み確率（noul / choice / score）を 1 フォワードパスで直接取得する。
    マルチモーダル ``Sequence[ContentPart]`` は Google Direct のフラット形式
    （text / image / document / audio）へ変換する。
    """

    _MAX_RETRIES = 6
    _RETRYABLE_STATUS_CODES = (429, 503)

    def __init__(
        self,
        api_key: str,
        model: str = "gemini-decision-1",
        endpoint: str = "https://generativelanguage.googleapis.com/v1beta",
        timeout_sec: float = 20.0,
        bypass_proxy: bool = False,
        min_interval_sec: float = 0.45,
        media_token_min: int = DEFAULT_MEDIA_TOKEN_MIN,
    ) -> None:
        if not api_key:
            raise ValueError("GeminiDecisionClient requires DECIDER_API_KEY or GEMINI_API_KEY.")
        self._api_key = api_key
        self._model = model
        self._endpoint = endpoint.rstrip("/")
        self._url = (
            self._endpoint
            if self._endpoint.endswith("/decisions")
            else f"{self._endpoint}/decisions"
        )
        self._timeout_sec = timeout_sec
        self._media_token_min = media_token_min
        # bypass_proxy=True のときのみプロキシを迂回する（既定は環境プロキシを尊重）
        self._opener = (
            urllib.request.build_opener(urllib.request.ProxyHandler({}))
            if bypass_proxy
            else urllib.request.build_opener()
        )
        # 同一・類似ペイロードの連打による QPS 制限を防ぐ最小インターバル。
        # 並列ソート（max_workers > 1）でも正しく間隔が空くようロックで保護する。
        self._min_interval_sec = min_interval_sec
        self._rate_lock = threading.Lock()
        self._last_call_ts: float | None = None

    def health_check(self) -> bool:
        """設定が有効か（API キーとモデル名）を確認する。"""
        return bool(self._api_key and self._model)

    @staticmethod
    def encode_input(state: StateInput) -> Any:
        """Google Direct ``input``（フラット content blocks）をエンコードする。"""
        if isinstance(state, str):
            return state
        parts = normalize_state_parts(state)
        if not parts:
            raise ValueError("state sequence must not be empty")
        has_media = any(p.kind != "text" for p in parts)
        if not has_media:
            return "\n".join(p.text or "" for p in parts)
        blocks: List[Dict[str, Any]] = []
        for part in parts:
            if part.kind == "text":
                blocks.append({"type": "text", "text": part.text or ""})
            elif part.kind == "image":
                block: Dict[str, Any] = {
                    "type": "image",
                    "data": base64.b64encode(part.data or b"").decode("ascii"),
                    "mime_type": part.mime_type or "image/png",
                }
                if part.resolution is not None:
                    block["resolution"] = part.resolution
                blocks.append(block)
            elif part.kind == "pdf":
                block = {
                    "type": "document",
                    "data": base64.b64encode(part.data or b"").decode("ascii"),
                    "mime_type": "application/pdf",
                }
                if part.resolution is not None:
                    block["resolution"] = part.resolution
                blocks.append(block)
            elif part.kind == "audio":
                blocks.append({
                    "type": "audio",
                    "data": base64.b64encode(part.data or b"").decode("ascii"),
                    "mime_type": part.mime_type or "audio/wav",
                })
            elif part.kind == "video":
                blocks.append({
                    "type": "video",
                    "data": base64.b64encode(part.data or b"").decode("ascii"),
                    "mime_type": part.mime_type or "video/mp4",
                })
            else:  # pragma: no cover - ContentPart で排除済み
                raise ValueError(f"Unsupported content part kind: {part.kind}")
        return blocks

    def _assert_media_tokens(
        self,
        state: StateInput,
        input_tokens: int,
        modality_map: Dict[str, int],
    ) -> None:
        """画像・PDF 呼び出しのトークン下限とモダリティ内訳を検証する。"""
        kinds = content_kinds(state)
        needs_media = "image" in kinds or "pdf" in kinds
        if self._media_token_min > 0 and needs_media and input_tokens < self._media_token_min:
            raise MediaTokenAssertionError(
                f"Gemini media token assertion failed: input_tokens={input_tokens} < "
                f"{self._media_token_min} (kinds={kinds})"
            )
        if modality_map and needs_media:
            if "image" in kinds and modality_map.get("image", 0) <= 0:
                raise MediaTokenAssertionError(
                    f"Gemini modality token assertion failed: image tokens missing "
                    f"(modalities={sorted(modality_map.keys())})"
                )
            if "pdf" in kinds:
                pdf_tokens = (
                    modality_map.get("document", 0)
                    + modality_map.get("pdf", 0)
                    + modality_map.get("image", 0)
                )
                if pdf_tokens <= 0:
                    raise MediaTokenAssertionError(
                        f"Gemini modality token assertion failed: document/pdf tokens missing "
                        f"(modalities={sorted(modality_map.keys())})"
                    )

    def decide(self, state: StateInput, questions: Dict[str, Dict[str, Any]]) -> SystemOneResponse:
        """POST /v1beta/decisions を実行して較正済み確率とトークン使用量を返す。"""
        payload = json.dumps(
            {
                "model": self._model,
                "input": self.encode_input(state),
                "questions": questions,
            },
            ensure_ascii=False,
        ).encode("utf-8")

        data: Dict[str, Any] = {}
        latency_ms = 0.0
        for attempt in range(self._MAX_RETRIES + 1):
            # 最小インターバル（QPS 制限対策・スレッドセーフ）
            if self._min_interval_sec > 0:
                with self._rate_lock:
                    now = time.monotonic()
                    if self._last_call_ts is not None:
                        wait_sec = self._min_interval_sec - (now - self._last_call_ts)
                        if wait_sec > 0:
                            time.sleep(wait_sec)
                    self._last_call_ts = time.monotonic()
            req = urllib.request.Request(
                self._url,
                data=payload,
                headers={
                    "Content-Type": "application/json",
                    "x-goog-api-key": self._api_key,
                },
                method="POST",
            )
            t0 = time.perf_counter()
            try:
                with self._opener.open(req, timeout=self._timeout_sec) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                latency_ms = (time.perf_counter() - t0) * 1000.0
                break
            except urllib.error.HTTPError as exc:
                err_body = exc.read().decode("utf-8", errors="replace")
                if exc.code in self._RETRYABLE_STATUS_CODES and attempt < self._MAX_RETRIES:
                    backoff_sec = _parse_retry_delay_sec(err_body, attempt)
                    logger.warning(
                        "Gemini Decisions API HTTP %d (attempt %d/%d); retrying in %.1fs",
                        exc.code,
                        attempt + 1,
                        self._MAX_RETRIES + 1,
                        backoff_sec,
                    )
                    time.sleep(backoff_sec)
                    continue
                raise RuntimeError(f"Gemini Decisions API HTTP {exc.code}: {err_body}") from exc
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
                if attempt < self._MAX_RETRIES:
                    backoff_sec = min(32.0, float(2 ** (attempt + 1)))
                    logger.warning(
                        "Gemini Decisions API transient error (%s, attempt %d/%d); retrying in %.1fs",
                        exc,
                        attempt + 1,
                        self._MAX_RETRIES + 1,
                        backoff_sec,
                    )
                    time.sleep(backoff_sec)
                    continue
                raise RuntimeError(f"Gemini Decisions API request failed: {exc}") from exc
        answers = data.get("answers", {})
        if not isinstance(answers, dict):
            raise RuntimeError(f"Unexpected Gemini Decisions API response: {data}")

        usage = data.get("usage", {})
        input_tokens = 0
        output_tokens = 0
        modality_map: Dict[str, int] = {}
        if isinstance(usage, dict):
            input_tokens = int(usage.get("total_input_tokens", 0) or 0)
            output_tokens = int(usage.get("total_output_tokens", 0) or 0)
            modality_map = _parse_modality_map(usage.get("input_tokens_by_modality"))

        self._assert_media_tokens(state, input_tokens, modality_map)

        return SystemOneResponse(
            answers=answers,
            latency_ms=latency_ms,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            input_tokens_by_modality=modality_map,
        )


def create_stage3_client(stage3_cfg: Optional[PathfinderConfig]) -> Optional[DecisionClient]:
    """Stage 3（上位モデル）用クライアントを生成する。設定が無ければ None。

    Args:
        stage3_cfg: `load_stage3_config()` が返した設定（None ならハイブリッド無効）。

    Returns:
        DecisionClient。設定が無ければ None。
    """
    if stage3_cfg is None:
        return None
    return create_client(stage3_cfg)


def create_client(cfg: PathfinderConfig) -> DecisionClient:
    """PathfinderConfig に基づき、ローカル／クラウド各プロバイダの DecisionClient を生成する。"""
    if cfg.provider == "mock":
        return MockDecisionClient()
    if cfg.provider == "systemone":
        is_local = "127.0.0.1" in cfg.endpoint or "localhost" in cfg.endpoint
        bypass = is_local if cfg.bypass_proxy is None else cfg.bypass_proxy
        return SystemOneHttpClient(
            endpoint=cfg.endpoint,
            model=cfg.model,
            api_key=cfg.api_key,
            timeout_sec=cfg.timeout_sec,
            bypass_proxy=bypass,
        )
    if cfg.provider == "gemini":
        bypass = False if cfg.bypass_proxy is None else cfg.bypass_proxy
        return GeminiDecisionClient(
            api_key=cfg.api_key,
            model=cfg.model,
            endpoint=cfg.endpoint,
            timeout_sec=cfg.timeout_sec,
            bypass_proxy=bypass,
            min_interval_sec=cfg.min_interval_sec,
        )
    raise ValueError(f"Unknown provider: {cfg.provider}")
