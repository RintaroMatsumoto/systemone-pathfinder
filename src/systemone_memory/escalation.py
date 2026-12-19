# -*- coding: utf-8 -*-
"""Hybrid Conformal Escalation 用 S2 クライアント（v0.10.0・stdlib のみ）。

現行 ``DecisionClient`` は確率 API 専用で構造化 JSON 生成を行えないため、
S2 エスカレーションは専用プロトコル ``EscalationClient`` で扱う。

- 生成系 JSON アダプタ: ``GeminiGenerateEscalator`` / ``OpenAICompatEscalator`` /
  ``CallableEscalator``（Paper 8 の Vertex AI ADC クライアントは CallableEscalator
  または EscalationClient 実装として同一インターフェースで接続する）
- 既存 DecisionClient ラッパ: ``DecisionClientEscalatorAdapter``
  （provider: systemone / gemini_decision / mock）
- 環境変数: ``MEMORY_ESCALATION_PROVIDER`` / ``_MODEL`` / ``_ENDPOINT`` /
  ``_API_KEY`` / ``_STRICT_PRIVACY``
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Mapping, Optional, Protocol, Tuple, runtime_checkable

from systemone_pathfinder.capabilities import is_local_endpoint

MEMORY_ESCALATION_PROVIDER_ENV = "MEMORY_ESCALATION_PROVIDER"
MEMORY_ESCALATION_MODEL_ENV = "MEMORY_ESCALATION_MODEL"
MEMORY_ESCALATION_ENDPOINT_ENV = "MEMORY_ESCALATION_ENDPOINT"
MEMORY_ESCALATION_API_KEY_ENV = "MEMORY_ESCALATION_API_KEY"
MEMORY_ESCALATION_STRICT_PRIVACY_ENV = "MEMORY_ESCALATION_STRICT_PRIVACY"

ESCALATION_PROVIDERS: Tuple[str, ...] = (
    "systemone",
    "gemini_decision",
    "mock",
    "gemini_generate",
    "openai_compat",
)
DEFAULT_S2_CLEAR_THRESHOLD = 0.65
DEFAULT_S2_MAX_OUTPUT_TOKENS = 256
DEFAULT_S2_TEMPERATURE = 0.0


@dataclass(frozen=True)
class EscalationRequest:
    """S2 への 1 回のエスカレーション要求（1 クラスタ分）。"""

    mode: str
    prompt_version: str
    state: str
    items: Tuple[Dict[str, Any], ...] = field(default_factory=tuple)
    schema_version: str = "1"


@dataclass(frozen=True)
class EscalationResponse:
    """S2 からの構造化応答（検証前）。"""

    payload: Dict[str, Any]
    raw_text: str = ""
    model_name: str = ""
    latency_ms: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0


@runtime_checkable
class EscalationClient(Protocol):
    """S2 構造化 JSON 生成クライアントの専用プロトコル。"""

    model_name: str
    local_only: bool

    def escalate(self, request: EscalationRequest) -> EscalationResponse:
        ...


def _coerce_response(
    result: Any,
    *,
    model_name: str,
    latency_ms: float = 0.0,
) -> EscalationResponse:
    """callable の戻り値を EscalationResponse へ正規化する。"""
    if isinstance(result, EscalationResponse):
        return result
    if isinstance(result, str):
        raw = result
        try:
            payload = json.loads(result)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Escalation callable returned invalid JSON string: {exc}") from exc
        if not isinstance(payload, dict):
            raise ValueError("Escalation callable JSON must decode to an object")
        return EscalationResponse(
            payload=payload,
            raw_text=raw,
            model_name=model_name,
            latency_ms=float(latency_ms),
        )
    if isinstance(result, Mapping):
        return EscalationResponse(
            payload=dict(result),
            model_name=model_name,
            latency_ms=float(latency_ms),
        )
    raise ValueError(
        f"Escalation callable must return EscalationResponse/dict/JSON str, got {type(result).__name__}"
    )


class CallableEscalator:
    """カスタム callable を EscalationClient にする薄いアダプタ。

    Paper 8 評価ハーネスの Vertex AI ADC ``gemini-3.8-flash`` クライアントや
    テスト用モックを同一インターフェースで接続するために使う。
    """

    def __init__(
        self,
        fn: Callable[[EscalationRequest], Any],
        *,
        model_name: str = "custom-callable",
        local_only: bool = False,
    ) -> None:
        if not callable(fn):
            raise ValueError("CallableEscalator requires a callable")
        self._fn = fn
        self.model_name = str(model_name or "custom-callable")
        self.local_only = bool(local_only)
        self.call_count = 0

    def escalate(self, request: EscalationRequest) -> EscalationResponse:
        t0 = time.perf_counter()
        self.call_count += 1
        raw = self._fn(request)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return _coerce_response(raw, model_name=self.model_name, latency_ms=elapsed_ms)


def wrap_callable_escalator(
    fn: Callable[[EscalationRequest], Any],
    *,
    model_name: str = "custom-callable",
    local_only: bool = False,
) -> CallableEscalator:
    """callable を ``CallableEscalator`` で包む。"""
    return CallableEscalator(fn, model_name=model_name, local_only=local_only)


def ensure_escalation_client(obj: Any, *, model_name: str = "custom-callable") -> EscalationClient:
    """EscalationClient 実装または callable を EscalationClient に正規化する。"""
    if hasattr(obj, "escalate") and callable(getattr(obj, "escalate")):
        if not hasattr(obj, "model_name"):
            try:
                setattr(obj, "model_name", model_name)
            except Exception:  # noqa: BLE001
                pass
        if not hasattr(obj, "local_only"):
            try:
                setattr(obj, "local_only", False)
            except Exception:  # noqa: BLE001
                pass
        return obj  # type: ignore[return-value]
    if callable(obj):
        return CallableEscalator(obj, model_name=model_name, local_only=False)
    raise ValueError(
        "stage3_escalator must implement EscalationClient (escalate/model_name/local_only) or be callable"
    )


def _extract_noul(answer: Any) -> float:
    if not isinstance(answer, dict):
        return 0.0
    for key in ("noul", "probability", "confidence"):
        if key in answer and answer[key] is not None:
            try:
                value = float(answer[key])
            except (TypeError, ValueError):
                return 0.0
            if value == value:
                return max(0.0, min(1.0, value))
    return 0.0


def _client_model_name(client: Any) -> str:
    for attr in ("model", "model_name", "_model", "_model_name"):
        value = getattr(client, attr, None)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return type(client).__name__


class DecisionClientEscalatorAdapter:
    """既存 ``DecisionClient``（確率 API）を ``EscalationClient`` として包む互換アダプタ。

    ``noul`` / ``choice`` の確率応答から §2.7.2 の構造化 JSON ペイロードを合成する。
    provider ``systemone`` / ``gemini_decision`` / ``mock`` で使われる。
    """

    def __init__(
        self,
        client: Any,
        *,
        model_name: Optional[str] = None,
        local_only: bool = False,
        clear_threshold: float = DEFAULT_S2_CLEAR_THRESHOLD,
    ) -> None:
        if not hasattr(client, "decide") or not callable(getattr(client, "decide")):
            raise ValueError("DecisionClientEscalatorAdapter requires a DecisionClient with decide()")
        self._client = client
        self.model_name = str(model_name or _client_model_name(client))
        self.local_only = bool(local_only)
        self.clear_threshold = float(clear_threshold)
        self.call_count = 0

    def _decide(self, state: str, questions: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
        self.call_count += 1
        resp = self._client.decide(state=state, questions=questions)
        return resp.answers if isinstance(resp.answers, dict) else {}

    def escalate(self, request: EscalationRequest) -> EscalationResponse:
        t0 = time.perf_counter()
        items = [dict(it) for it in request.items if isinstance(it, dict)]
        out_items: list[Dict[str, Any]] = []
        if request.mode == "keep_only":
            for item in items:
                eid = str(item.get("id") or item.get("entry_id") or "")
                text = str(item.get("text") or "")
                state = f"{request.state}\nFocus item ({eid}): {text}"
                keep_questions: Dict[str, Dict[str, Any]] = {
                    "clear_keep": {
                        "type": "noul",
                        "instructions": (
                            "Should this held memory be cleared as a keep without human review? "
                            "It must remain kept and must not be archived."
                        ),
                    }
                }
                answers = self._decide(state, keep_questions)
                prob = _extract_noul(answers.get("clear_keep"))
                decision = "clear_keep" if prob >= self.clear_threshold else "still_uncertain"
                out_items.append(
                    {
                        "id": eid,
                        "decision": decision,
                        "confidence": round(prob, 6),
                    }
                )
        else:
            for item in items:
                eid = str(item.get("id") or item.get("entry_id") or "")
                text = str(item.get("text") or "")
                others = [it for it in items if str(it.get("id") or it.get("entry_id") or "") != eid]
                state = f"{request.state}\nFocus item ({eid}): {text}"
                full_questions: Dict[str, Dict[str, Any]] = {
                    "replaced": {
                        "type": "noul",
                        "instructions": (
                            "Is the focus item superseded or replaced by another item in this cluster?"
                        ),
                    }
                }
                if others:
                    criteria: Dict[str, str] = {
                        str(it.get("id") or it.get("entry_id") or ""): str(it.get("text") or "")[:200]
                        for it in others
                    }
                    full_questions["target"] = {
                        "type": "choice",
                        "instructions": "Which other item supersedes the focus item?",
                        "criteria": criteria,
                    }
                answers = self._decide(state, full_questions)
                p_replaced = _extract_noul(answers.get("replaced"))
                target: Optional[str] = None
                if others:
                    tans = answers.get("target")
                    if isinstance(tans, dict):
                        probs = tans.get("probabilities")
                        if isinstance(probs, dict) and probs:
                            best = max(probs, key=lambda k: float(probs[k]))
                            if best in [str(it.get("id") or it.get("entry_id") or "") for it in others]:
                                target = best
                        choice = tans.get("choice")
                        if target is None and choice in [str(it.get("id") or it.get("entry_id") or "") for it in others]:
                            target = str(choice)
                if p_replaced >= 0.5 and target is not None:
                    out_items.append(
                        {
                            "id": eid,
                            "decision": "archive_candidate",
                            "relation": "supersedes",
                            "supersedes_target": target,
                            "p_replaced": round(p_replaced, 6),
                            "confidence": round(p_replaced, 6),
                        }
                    )
                elif p_replaced <= 0.35:
                    out_items.append(
                        {
                            "id": eid,
                            "decision": "keep_clear",
                            "relation": "unrelated_or_additive",
                            "supersedes_target": None,
                            "p_replaced": round(p_replaced, 6),
                            "confidence": round(1.0 - p_replaced, 6),
                        }
                    )
                else:
                    out_items.append(
                        {
                            "id": eid,
                            "decision": "uncertain",
                            "relation": None,
                            "supersedes_target": None,
                            "p_replaced": round(p_replaced, 6),
                            "confidence": round(abs(p_replaced - 0.5) * 2.0, 6),
                        }
                    )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        raw = json.dumps({"items": out_items}, ensure_ascii=False)
        return EscalationResponse(
            payload={"items": out_items},
            raw_text=raw,
            model_name=self.model_name,
            latency_ms=elapsed_ms,
            input_tokens=0,
            output_tokens=0,
        )


def _post_json(
    url: str,
    payload: Dict[str, Any],
    *,
    headers: Optional[Dict[str, str]] = None,
    timeout_sec: float = 60.0,
) -> Dict[str, Any]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req_headers = {"Content-Type": "application/json"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, data=data, headers=req_headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=float(timeout_sec)) as resp:  # noqa: S310
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", errors="replace")[:300]
        except Exception:  # noqa: BLE001
            pass
        raise RuntimeError(f"Escalation HTTP {exc.code}: {body}") from exc
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"Escalation request failed: {type(exc).__name__}: {exc}") from exc
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Escalation API returned non-JSON response: {exc}") from exc
    if not isinstance(parsed, dict):
        raise RuntimeError("Escalation API response must be a JSON object")
    return parsed


class GeminiGenerateEscalator:
    """Gemini ``generateContent`` で構造化 JSON を取得する生成系アダプタ（stdlib のみ）。"""

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        endpoint: str = "",
        timeout_sec: float = 60.0,
        local_only: Optional[bool] = None,
        max_output_tokens: int = DEFAULT_S2_MAX_OUTPUT_TOKENS,
        temperature: float = DEFAULT_S2_TEMPERATURE,
    ) -> None:
        if not str(api_key).strip():
            raise ValueError("gemini_generate requires MEMORY_ESCALATION_API_KEY or GEMINI_API_KEY")
        if not str(model).strip():
            raise ValueError("gemini_generate requires MEMORY_ESCALATION_MODEL")
        self._api_key = str(api_key).strip()
        self.model_name = str(model).strip()
        self._endpoint = str(endpoint).strip().rstrip("/") or "https://generativelanguage.googleapis.com/v1beta"
        self._timeout_sec = float(timeout_sec)
        self.local_only = bool(local_only) if local_only is not None else is_local_endpoint("gemini", self._endpoint)
        self._max_output_tokens = int(max_output_tokens)
        self._temperature = float(temperature)

    def _url(self) -> str:
        if self._endpoint.endswith(":generateContent"):
            return self._endpoint
        return f"{self._endpoint}/models/{self.model_name}:generateContent"

    def escalate(self, request: EscalationRequest) -> EscalationResponse:
        t0 = time.perf_counter()
        payload = {
            "contents": [{"role": "user", "parts": [{"text": request.state}]}],
            "generationConfig": {
                "temperature": self._temperature,
                "maxOutputTokens": self._max_output_tokens,
                "responseMimeType": "application/json",
            },
        }
        data = _post_json(
            self._url(),
            payload,
            headers={"x-goog-api-key": self._api_key},
            timeout_sec=self._timeout_sec,
        )
        text = ""
        try:
            candidates = data.get("candidates") or []
            parts = ((candidates[0] or {}).get("content") or {}).get("parts") or []
            text = "".join(str(p.get("text", "")) for p in parts if isinstance(p, dict))
        except Exception:  # noqa: BLE001
            text = ""
        if not text.strip():
            raise RuntimeError("gemini_generate returned empty text")
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"gemini_generate returned invalid JSON: {exc}") from exc
        if not isinstance(parsed, dict):
            raise RuntimeError("gemini_generate JSON must be an object")
        usage = data.get("usageMetadata") or {}
        return EscalationResponse(
            payload=parsed,
            raw_text=text,
            model_name=self.model_name,
            latency_ms=(time.perf_counter() - t0) * 1000.0,
            input_tokens=int(usage.get("promptTokenCount", 0) or 0),
            output_tokens=int(usage.get("candidatesTokenCount", 0) or 0),
        )


class OpenAICompatEscalator:
    """OpenAI 互換 ``/chat/completions`` で JSON を取得する生成系アダプタ（stdlib のみ）。"""

    def __init__(
        self,
        *,
        endpoint: str,
        model: str,
        api_key: str = "",
        timeout_sec: float = 60.0,
        local_only: Optional[bool] = None,
        max_output_tokens: int = DEFAULT_S2_MAX_OUTPUT_TOKENS,
        temperature: float = DEFAULT_S2_TEMPERATURE,
    ) -> None:
        if not str(endpoint).strip():
            raise ValueError("openai_compat requires MEMORY_ESCALATION_ENDPOINT")
        if not str(model).strip():
            raise ValueError("openai_compat requires MEMORY_ESCALATION_MODEL")
        self._endpoint = str(endpoint).strip().rstrip("/")
        self.model_name = str(model).strip()
        self._api_key = str(api_key).strip()
        self._timeout_sec = float(timeout_sec)
        self.local_only = bool(local_only) if local_only is not None else is_local_endpoint("systemone", self._endpoint)
        self._max_output_tokens = int(max_output_tokens)
        self._temperature = float(temperature)

    def _url(self) -> str:
        if self._endpoint.endswith("/chat/completions"):
            return self._endpoint
        return f"{self._endpoint}/chat/completions"

    def escalate(self, request: EscalationRequest) -> EscalationResponse:
        t0 = time.perf_counter()
        payload = {
            "model": self.model_name,
            "messages": [{"role": "user", "content": request.state}],
            "temperature": self._temperature,
            "max_tokens": self._max_output_tokens,
            "response_format": {"type": "json_object"},
        }
        headers: Dict[str, str] = {}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        data = _post_json(self._url(), payload, headers=headers, timeout_sec=self._timeout_sec)
        text = ""
        try:
            choices = data.get("choices") or []
            msg = (choices[0] or {}).get("message") or {}
            text = str(msg.get("content") or "")
        except Exception:  # noqa: BLE001
            text = ""
        if not text.strip():
            raise RuntimeError("openai_compat returned empty content")
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"openai_compat returned invalid JSON: {exc}") from exc
        if not isinstance(parsed, dict):
            raise RuntimeError("openai_compat JSON must be an object")
        usage = data.get("usage") or {}
        return EscalationResponse(
            payload=parsed,
            raw_text=text,
            model_name=self.model_name,
            latency_ms=(time.perf_counter() - t0) * 1000.0,
            input_tokens=int(usage.get("prompt_tokens", 0) or 0),
            output_tokens=int(usage.get("completion_tokens", 0) or 0),
        )


def read_strict_privacy_env(env: Optional[Mapping[str, str]] = None) -> bool:
    raw = (env.get(MEMORY_ESCALATION_STRICT_PRIVACY_ENV, "") if env is not None else os.getenv(MEMORY_ESCALATION_STRICT_PRIVACY_ENV, ""))
    return str(raw).strip().lower() in ("1", "true", "yes", "on")


def create_escalator_from_env(
    env: Optional[Mapping[str, str]] = None,
    *,
    strict_privacy: Optional[bool] = None,
) -> Optional[EscalationClient]:
    """環境変数から EscalationClient を構築する（未設定は None）。"""
    source: Mapping[str, str] = env if env is not None else os.environ

    def get(key: str) -> str:
        return str(source.get(key, "")).strip()

    provider = get(MEMORY_ESCALATION_PROVIDER_ENV).lower()
    if not provider:
        return None
    if provider not in ESCALATION_PROVIDERS:
        raise ValueError(
            f"Unsupported {MEMORY_ESCALATION_PROVIDER_ENV}={provider!r}. "
            f"Choose from: {', '.join(ESCALATION_PROVIDERS)}"
        )
    model = get(MEMORY_ESCALATION_MODEL_ENV)
    endpoint = get(MEMORY_ESCALATION_ENDPOINT_ENV)
    api_key = get(MEMORY_ESCALATION_API_KEY_ENV)
    strict = read_strict_privacy_env(source) if strict_privacy is None else bool(strict_privacy)

    if provider == "mock":
        from systemone_pathfinder.client import MockDecisionClient

        return DecisionClientEscalatorAdapter(
            MockDecisionClient(),
            model_name=model or "mock",
            local_only=True,
        )

    if provider in ("systemone", "gemini_decision"):
        from dataclasses import replace

        from systemone_pathfinder.config import load_config
        from systemone_pathfinder.providers import create_client

        cfg = load_config()
        prov = "systemone" if provider == "systemone" else "gemini"
        default_endpoint = "http://127.0.0.1:8001" if prov == "systemone" else "https://generativelanguage.googleapis.com/v1beta"
        default_model = "strands-decider-e2b" if prov == "systemone" else "gemini-decision-1"
        eff_endpoint = endpoint or default_endpoint
        eff_model = model or default_model
        eff_key = api_key
        if not eff_key and prov == "gemini":
            eff_key = str(source.get("GEMINI_API_KEY", "")).strip()
        cfg = replace(
            cfg,
            provider=prov,  # type: ignore[arg-type]
            endpoint=eff_endpoint.rstrip("/"),
            model=eff_model,
            api_key=eff_key,
        )
        client = create_client(cfg)
        local_only = is_local_endpoint(prov, eff_endpoint)
        return DecisionClientEscalatorAdapter(client, model_name=eff_model, local_only=local_only)

    if provider == "gemini_generate":
        eff_key = api_key or str(source.get("GEMINI_API_KEY", "")).strip()
        eff_endpoint = endpoint or "https://generativelanguage.googleapis.com/v1beta"
        local_only = is_local_endpoint("gemini", eff_endpoint)
        return GeminiGenerateEscalator(
            api_key=eff_key,
            model=model or "gemini-3.8-flash",
            endpoint=eff_endpoint,
            local_only=local_only and not (strict and not local_only),
        )

    # openai_compat
    local_only = is_local_endpoint("systemone", endpoint)
    return OpenAICompatEscalator(
        endpoint=endpoint,
        model=model or "gpt-4o-mini",
        api_key=api_key,
        local_only=local_only,
    )


__all__ = [
    "CallableEscalator",
    "DEFAULT_S2_CLEAR_THRESHOLD",
    "DEFAULT_S2_MAX_OUTPUT_TOKENS",
    "DEFAULT_S2_TEMPERATURE",
    "DecisionClientEscalatorAdapter",
    "ESCALATION_PROVIDERS",
    "EscalationClient",
    "EscalationRequest",
    "EscalationResponse",
    "GeminiGenerateEscalator",
    "MEMORY_ESCALATION_API_KEY_ENV",
    "MEMORY_ESCALATION_ENDPOINT_ENV",
    "MEMORY_ESCALATION_MODEL_ENV",
    "MEMORY_ESCALATION_PROVIDER_ENV",
    "MEMORY_ESCALATION_STRICT_PRIVACY_ENV",
    "OpenAICompatEscalator",
    "create_escalator_from_env",
    "ensure_escalation_client",
    "read_strict_privacy_env",
    "wrap_callable_escalator",
]
