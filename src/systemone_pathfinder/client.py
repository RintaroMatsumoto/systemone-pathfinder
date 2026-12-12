"""/v1/systemone プロトコル準拠のデシジョンモデルクライアント。"""

from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Dict, Protocol

logger = logging.getLogger(__name__)


def _as_int(value: Any) -> int:
    """Convert a token count from an API response to int, defaulting to 0."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


@dataclass(frozen=True)
class SystemOneResponse:
    """System One API の単一リクエスト結果。"""

    answers: Dict[str, Dict[str, Any]]
    latency_ms: float
    input_tokens: int = 0
    output_tokens: int = 0


class DecisionClient(Protocol):
    """デシジョンモデル呼び出しの抽象プロトコル。"""

    def decide(self, state: str, questions: Dict[str, Dict[str, Any]]) -> SystemOneResponse:
        """状態と質問辞書を受け取り、構造化判定結果を返す。"""
        ...


class SystemOneHttpClient:
    """HTTP POST (/v1/systemone) 経由で Strands Decider / Jev を呼び出すクライアント。"""

    def __init__(
        self,
        endpoint: str,
        model: str,
        api_key: str = "",
        timeout_sec: float = 5.0,
        bypass_proxy: bool = True,
    ) -> None:
        self._url = f"{endpoint.rstrip('/')}/v1/systemone"
        self._model = model
        self._api_key = api_key
        self._timeout_sec = timeout_sec
        self._opener = (
            urllib.request.build_opener(urllib.request.ProxyHandler({}))
            if bypass_proxy
            else urllib.request.build_opener()
        )

    def health_check(self) -> bool:
        """エンドポイントの /health 疎通を確認する。"""
        health_url = self._url.rsplit("/v1/systemone", 1)[0] + "/health"
        req = urllib.request.Request(health_url, method="GET")
        try:
            with self._opener.open(req, timeout=min(self._timeout_sec, 3.0)) as resp:
                return 200 <= resp.status < 300
        except urllib.error.URLError as exc:
            logger.warning("Health check failed for %s: %s", health_url, exc)
            return False

    def decide(self, state: str, questions: Dict[str, Dict[str, Any]]) -> SystemOneResponse:
        """POST /v1/systemone を実行して判定結果を返す。

        Args:
            state: 評価対象のコンテキスト文字列。
            questions: choice / noul / score 質問の辞書。

        Returns:
            SystemOneResponse オブジェクト。

        Raises:
            RuntimeError: 通信エラーまたは不正レスポンス時。
        """
        payload = json.dumps(
            {"model": self._model, "state": state, "questions": questions},
            ensure_ascii=False,
        ).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"

        req = urllib.request.Request(self._url, data=payload, headers=headers, method="POST")
        t0 = time.perf_counter()
        try:
            with self._opener.open(req, timeout=self._timeout_sec) as resp:
                body = resp.read().decode("utf-8")
                data = json.loads(body)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"SystemOne API request failed ({self._url}): {exc}") from exc

        latency_ms = (time.perf_counter() - t0) * 1000.0
        answers = data.get("answers", {})
        if not isinstance(answers, dict):
            raise RuntimeError(f"Unexpected response format from {self._url}: {data}")

        usage = data.get("usage") or {}
        if not isinstance(usage, dict):
            usage = {}
        input_tokens = _as_int(
            usage.get("total_input_tokens") or usage.get("input_tokens") or usage.get("prompt_tokens")
        )
        output_tokens = _as_int(
            usage.get("total_output_tokens") or usage.get("output_tokens") or usage.get("completion_tokens")
        )

        logger.debug("SystemOne decide completed in %.1f ms (%d questions)", latency_ms, len(questions))
        return SystemOneResponse(
            answers=answers,
            latency_ms=latency_ms,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
        )


class MockDecisionClient:
    """オフライン検証および単体テスト用のモッククライアント。"""

    def __init__(
        self,
        scorer: Callable[[str, Dict[str, Any]], Dict[str, Any]] | None = None,
        simulated_latency_ms: float = 0.5,
    ) -> None:
        self._scorer = scorer
        self._simulated_latency_ms = simulated_latency_ms
        self.call_count = 0

    def decide(self, state: str, questions: Dict[str, Dict[str, Any]]) -> SystemOneResponse:
        """ルールベースまたはカスタム関数で疑似確率を返す。"""
        self.call_count += 1
        answers: Dict[str, Dict[str, Any]] = {}
        for q_id, q_spec in questions.items():
            if self._scorer is not None:
                answers[q_id] = self._scorer(state, q_spec)
                continue

            q_type = q_spec.get("type", "choice")
            if q_type == "choice":
                criteria: Dict[str, str] = q_spec.get("criteria", {})
                scores = self._keyword_overlap_scores(state, criteria)
                best_key = max(scores, key=lambda k: scores[k]) if scores else ""
                answers[q_id] = {
                    "choice": best_key,
                    "confidence": scores.get(best_key, 0.0),
                    "probabilities": scores,
                }
            elif q_type == "noul":
                prob = self._default_noul_score(state, q_spec)
                answers[q_id] = {"probability": prob, "confidence": prob}
            else:
                answers[q_id] = {"score": 0.5, "confidence": 0.5}

        return SystemOneResponse(answers=answers, latency_ms=self._simulated_latency_ms)

    @staticmethod
    def _keyword_overlap_scores(state: str, criteria: Dict[str, str]) -> Dict[str, float]:
        """state 内のクエリ語句と criteria 説明文の簡易一致度から確率分布を作る。"""
        if not criteria:
            return {}
        state_lower = state.lower()
        raw: Dict[str, float] = {}
        for key, desc in criteria.items():
            tokens = [t for t in desc.lower().replace("/", " ").replace("_", " ").split() if len(t) >= 2]
            hits = sum(1 for t in tokens if t in state_lower)
            raw[key] = 0.05 + hits * 0.45
        total = sum(raw.values())
        return {k: v / total for k, v in raw.items()}

    @staticmethod
    def _default_noul_score(state: str, q_spec: Dict[str, Any]) -> float:
        """noul 質問に対する簡易スコアを返す。"""
        instructions = str(q_spec.get("instructions", "")).lower()
        state_lower = state.lower()
        tokens = [t for t in instructions.split() if len(t) >= 3]
        if not tokens:
            return 0.5
        hits = sum(1 for t in tokens if t in state_lower)
        return min(0.95, 0.1 + 0.3 * hits)
