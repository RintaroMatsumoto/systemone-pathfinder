"""ローカル／クラウド デシジョンモデル連携プロバイダモジュール（ネイティブ System 1 専用）。

対応プロバイダ:
- systemone : ローカル Strands Decider v2 / Laya、クラウド Jev（/v1/systemone 互換）
- gemini    : Google Gemini Decisions API（`v1beta/decisions`, `gemini-decision-1`, 外部依存ゼロ）
- mock      : オフライン検証・CI 用モック
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Dict, Optional

from .client import DecisionClient, MockDecisionClient, SystemOneHttpClient, SystemOneResponse
from .config import PathfinderConfig

logger = logging.getLogger(__name__)


def _parse_retry_delay_sec(err_body: str, attempt: int) -> float:
    """エラーメッセージ中の retry in Xs を抽出し、無ければ指数バックオフを返す。"""
    m = re.search(r"retry\s+in\s+(\d+(?:\.\d+)?)s", err_body, re.IGNORECASE)
    if m:
        return min(70.0, float(m.group(1)) + 1.5)
    return min(64.0, float(2 ** (attempt + 1)))


class GeminiDecisionClient:
    """Google Gemini Decisions API (`v1beta/decisions`, `gemini-decision-1`) クライアント（外部依存ゼロ）。

    テキスト生成を行わず（total_output_tokens = 0）、/v1/systemone 互換の
    較正済み確率（noul / choice / score）を 1 フォワードパスで直接取得する。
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

    def decide(self, state: str, questions: Dict[str, Dict[str, Any]]) -> SystemOneResponse:
        """POST /v1beta/decisions を実行して較正済み確率とトークン使用量を返す。"""
        payload = json.dumps(
            {
                "model": self._model,
                "input": state,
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
        if isinstance(usage, dict):
            input_tokens = int(usage.get("total_input_tokens", 0) or 0)
            output_tokens = int(usage.get("total_output_tokens", 0) or 0)

        return SystemOneResponse(
            answers=answers,
            latency_ms=latency_ms,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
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
