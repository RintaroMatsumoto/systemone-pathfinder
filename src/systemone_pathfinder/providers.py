"""ローカル／クラウド デシジョンモデル連携プロバイダモジュール。

対応プロバイダ:
- systemone     : ローカル Strands Decider v2 / Laya、クラウド Jev（/v1/systemone 互換）
- gemini        : Google Gemini REST API（標準ライブラリ urllib のみ、外部依存ゼロ）
- openai_compat : OpenAI / vLLM / Ollama / OpenRouter 互換 API（標準ライブラリ urllib のみ）
- bedrock       : Amazon AWS Bedrock Converse API（オプション依存 boto3）
- mock          : オフライン検証・CI 用モック
"""

from __future__ import annotations

import json
import logging
import re
import time
import urllib.error
import urllib.request
from typing import Any, Dict

from .calibration import clip_prob
from .client import DecisionClient, MockDecisionClient, SystemOneHttpClient, SystemOneResponse
from .config import PathfinderConfig

logger = logging.getLogger(__name__)


def _build_structured_decision_prompt(state: str, questions: Dict[str, Dict[str, Any]]) -> str:
    """非 SystemOne モデル（Gemini / OpenAI / Bedrock）向けに確率 JSON 出力を要求するプロンプトを構築する。"""
    spec_lines: list[str] = []
    for q_id, q_spec in questions.items():
        q_type = q_spec.get("type", "noul")
        inst = q_spec.get("instructions", "")
        if q_type == "choice":
            criteria = q_spec.get("criteria", {})
            crit_str = json.dumps(criteria, ensure_ascii=False)
            spec_lines.append(
                f'- "{q_id}" (type=choice): {inst}\n'
                f"  criteria={crit_str}\n"
                f'  Return {{"probabilities": {{<key>: <float in [0,1] summing to 1.0>}}}}'
            )
        else:
            spec_lines.append(
                f'- "{q_id}" (type=noul): {inst}\n'
                f'  Return {{"noul": <calibrated probability float in [0.0, 1.0]>}}'
            )

    return (
        "You are a calibrated probability estimator. Do NOT explain or write prose.\n"
        "Respond ONLY with a valid JSON object mapping each question_id to its probability object.\n\n"
        f"=== STATE ===\n{state}\n\n"
        "=== QUESTIONS ===\n"
        + "\n".join(spec_lines)
        + "\n\nOutput valid JSON only:"
    )


def _parse_json_answers(raw_text: str, questions: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """モデル出力テキストから JSON を抽出し、SystemOneResponse 互換の answers 辞書へ正規化する。"""
    cleaned = raw_text.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, re.DOTALL)
    if fence:
        cleaned = fence.group(1)
    else:
        brace = re.search(r"\{.*\}", cleaned, re.DOTALL)
        if brace:
            cleaned = brace.group(0)

    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        logger.warning("Failed to parse JSON decision output: %s", exc)
        parsed = {}

    if isinstance(parsed, dict) and "answers" in parsed and isinstance(parsed["answers"], dict):
        parsed = parsed["answers"]

    answers: Dict[str, Dict[str, Any]] = {}
    for q_id, q_spec in questions.items():
        q_type = q_spec.get("type", "noul")
        item = parsed.get(q_id, {}) if isinstance(parsed, dict) else {}
        if q_type == "choice":
            criteria: Dict[str, str] = q_spec.get("criteria", {})
            raw_probs = item.get("probabilities", item) if isinstance(item, dict) else {}
            probs: Dict[str, float] = {}
            for key in criteria:
                try:
                    val = float(raw_probs.get(key, 1e-4))
                except (TypeError, ValueError):
                    val = 1e-4
                probs[key] = clip_prob(val, 1e-6)
            total = sum(probs.values()) or 1.0
            probs = {k: v / total for k, v in probs.items()}
            best = max(probs, key=probs.get) if probs else ""
            answers[q_id] = {
                "choice": best,
                "confidence": probs.get(best, 0.0),
                "probabilities": probs,
            }
        else:
            p_val = 0.5
            if isinstance(item, (int, float)):
                p_val = float(item)
            elif isinstance(item, dict):
                for key in ("noul", "probability", "confidence", "score"):
                    if key in item and item[key] is not None:
                        try:
                            p_val = float(item[key])
                            break
                        except (TypeError, ValueError):
                            pass
            safe_p = clip_prob(p_val, 1e-6)
            answers[q_id] = {"noul": safe_p, "probability": safe_p, "confidence": safe_p}
    return answers


class GeminiDecisionClient:
    """Google Gemini Decisions API (`v1beta/decisions`, `gemini-decision-1`) クライアント（外部依存ゼロ）。

    テキスト生成を行わず（total_output_tokens = 0）、/v1/systemone 互換の
    較正済み確率（noul / choice / score）を 1 フォワードパスで直接取得する。
    """

    def __init__(
        self,
        api_key: str,
        model: str = "gemini-decision-1",
        endpoint: str = "https://generativelanguage.googleapis.com/v1beta",
        timeout_sec: float = 15.0,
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

    def health_check(self) -> bool:
        """設定が有効か（API キーとモデル名）を確認する。"""
        return bool(self._api_key and self._model)

    def decide(self, state: str, questions: Dict[str, Dict[str, Any]]) -> SystemOneResponse:
        payload = json.dumps(
            {
                "model": self._model,
                "input": state,
                "questions": questions,
            },
            ensure_ascii=False,
        ).encode("utf-8")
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
            with urllib.request.urlopen(req, timeout=self._timeout_sec) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"Gemini Decisions API HTTP {exc.code}: {err_body}") from exc
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"Gemini Decisions API request failed: {exc}") from exc

        latency_ms = (time.perf_counter() - t0) * 1000.0
        answers = data.get("answers", {})
        if not isinstance(answers, dict):
            raise RuntimeError(f"Unexpected Gemini Decisions API response: {data}")
        return SystemOneResponse(answers=answers, latency_ms=latency_ms)


class OpenAICompatibleDecisionClient:
    """OpenAI / vLLM / Ollama / OpenRouter 互換 `/v1/chat/completions` クライアント（外部依存ゼロ）。"""

    def __init__(
        self,
        endpoint: str = "https://api.openai.com/v1",
        model: str = "gpt-4o-mini",
        api_key: str = "",
        timeout_sec: float = 15.0,
        bypass_proxy: bool = False,
    ) -> None:
        self._url = f"{endpoint.rstrip('/')}/chat/completions"
        self._model = model
        self._api_key = api_key
        self._timeout_sec = timeout_sec
        self._opener = (
            urllib.request.build_opener(urllib.request.ProxyHandler({}))
            if bypass_proxy
            else urllib.request.build_opener()
        )

    def health_check(self) -> bool:
        """エンドポイント設定が有効か確認する。"""
        return bool(self._url and self._model)

    def decide(self, state: str, questions: Dict[str, Dict[str, Any]]) -> SystemOneResponse:
        prompt = _build_structured_decision_prompt(state, questions)
        payload = json.dumps(
            {
                "model": self._model,
                "temperature": 0.0,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": "Return calibrated probabilities as strict JSON only."},
                    {"role": "user", "content": prompt},
                ],
            },
            ensure_ascii=False,
        ).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"

        req = urllib.request.Request(self._url, data=payload, headers=headers, method="POST")
        t0 = time.perf_counter()
        try:
            with self._opener.open(req, timeout=self._timeout_sec) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"OpenAI-compatible API request failed ({self._url}): {exc}") from exc

        latency_ms = (time.perf_counter() - t0) * 1000.0
        choices = data.get("choices", [])
        text = str(choices[0].get("message", {}).get("content", "")) if choices else ""
        return SystemOneResponse(answers=_parse_json_answers(text, questions), latency_ms=latency_ms)


class BedrockDecisionClient:
    """Amazon AWS Bedrock Converse API を用いた DecisionClient（オプション依存 boto3）。"""

    def __init__(self, model_id: str, region_name: str = "us-east-1") -> None:
        try:
            import boto3  # type: ignore[import-not-found]
        except ImportError as exc:
            raise ImportError(
                "BedrockDecisionClient requires boto3. Install with: pip install 'systemone-pathfinder[aws]'"
            ) from exc
        self._model_id = model_id
        self._client = boto3.client("bedrock-runtime", region_name=region_name)

    def health_check(self) -> bool:
        return bool(self._model_id)

    def decide(self, state: str, questions: Dict[str, Dict[str, Any]]) -> SystemOneResponse:
        prompt = _build_structured_decision_prompt(state, questions)
        t0 = time.perf_counter()
        resp = self._client.converse(
            modelId=self._model_id,
            messages=[{"role": "user", "content": [{"text": prompt}]}],
            inferenceConfig={"temperature": 0.0, "maxTokens": 512},
        )
        latency_ms = (time.perf_counter() - t0) * 1000.0
        contents = resp.get("output", {}).get("message", {}).get("content", [])
        text = str(contents[0].get("text", "")) if contents else ""
        return SystemOneResponse(answers=_parse_json_answers(text, questions), latency_ms=latency_ms)


def create_client(cfg: PathfinderConfig) -> DecisionClient:
    """PathfinderConfig に基づき、ローカル／クラウド各プロバイダの DecisionClient を生成する。"""
    if cfg.provider == "mock":
        return MockDecisionClient()
    if cfg.provider == "systemone":
        is_local = "127.0.0.1" in cfg.endpoint or "localhost" in cfg.endpoint
        return SystemOneHttpClient(
            endpoint=cfg.endpoint,
            model=cfg.model,
            api_key=cfg.api_key,
            timeout_sec=cfg.timeout_sec,
            bypass_proxy=is_local,
        )
    if cfg.provider == "gemini":
        return GeminiDecisionClient(
            api_key=cfg.api_key,
            model=cfg.model,
            endpoint=cfg.endpoint,
            timeout_sec=cfg.timeout_sec,
        )
    if cfg.provider == "openai_compat":
        is_local = "127.0.0.1" in cfg.endpoint or "localhost" in cfg.endpoint
        return OpenAICompatibleDecisionClient(
            endpoint=cfg.endpoint,
            model=cfg.model,
            api_key=cfg.api_key,
            timeout_sec=cfg.timeout_sec,
            bypass_proxy=is_local,
        )
    if cfg.provider == "bedrock":
        return BedrockDecisionClient(model_id=cfg.model, region_name=cfg.aws_region)
    raise ValueError(f"Unknown provider: {cfg.provider}")
