# -*- coding: utf-8 -*-
"""Paper 4 Stage 3: 本実験ハーネス用 API クライアント・キャッシュ・OCR・評価補助。

秘密情報の取り扱い:
- API キーは環境変数（OPENCODE_GO_API_KEY / GEMINI_API_KEY）または実行時引数のみ。
- コード・ログ・JSON にキー・ADC トークン・プロジェクト ID を出力しない。
"""

from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from systemone_gate.gatekeeper import _score_answers  # noqa: E402
from systemone_pathfinder.calibration import compute_brier_score, compute_ece  # noqa: E402
from systemone_pathfinder.client import ContentPart, MockDecisionClient  # noqa: E402
from systemone_pathfinder.config import load_dotenv  # noqa: E402
from systemone_pathfinder.stats import clopper_pearson_ci, mcnemar_exact_test  # noqa: E402

OPENCODE_BASE = "https://opencode.ai/inference/go/systemone"
GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta"
VERTEX_ALLOWED_MODELS = ("gemini-3.5-flash-lite", "gemini-3.8-flash")
PRICING = {
    "gemini-decision-2": {"input_per_m": 0.10, "output_per_m": 0.0},
    "gpt-6-luna-decision": {"input_per_m": 0.0, "output_per_m": 0.0},  # Go Plus 枠（参考: 単価未取得）
    "gemini-3.5-flash-lite": {"input_per_m": 0.10, "output_per_m": 0.40},
    "gemini-3.8-flash": {"input_per_m": 0.75, "output_per_m": 3.75},
    "gemini-embedding-2": {"input_per_m": 0.0, "output_per_m": 0.0},  # 単価未確認（コストは未取得として報告）
}


class BudgetExceeded(RuntimeError):
    """max_api_calls 上限超過。"""


@dataclass
class Budget:
    """API 呼び出し数・トークン・概算コストの予算管理。"""

    max_api_calls: int
    pricing: Dict[str, Dict[str, float]] = field(default_factory=lambda: PRICING)
    calls: List[Dict[str, Any]] = field(default_factory=list)
    errors: List[Dict[str, Any]] = field(default_factory=list)
    cache_hits: int = 0
    api_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    estimated_cost_usd: float = 0.0
    _lock: Any = field(default_factory=threading.Lock, repr=False)

    def reserve(self) -> None:
        """API を 1 回呼び出す前に上限を検査し、呼び出し数を 1 増やす。"""
        with self._lock:
            if self.api_calls + 1 > self.max_api_calls:
                raise BudgetExceeded(f"max_api_calls={self.max_api_calls} exceeded")
            self.api_calls += 1

    def note_cache_hit(self) -> None:
        """キャッシュヒット数をスレッド安全に加算する。"""
        with self._lock:
            self.cache_hits += 1

    def record(self, row: Dict[str, Any]) -> None:
        """API 呼び出し記録を追加し、集計する。"""
        with self._lock:
            self.calls.append(row)
            self.input_tokens += int(row.get("input_tokens", 0) or 0)
            self.output_tokens += int(row.get("output_tokens", 0) or 0)
            self.estimated_cost_usd += float(row.get("estimated_cost_usd", 0.0) or 0.0)

    def record_error(self, meta: Dict[str, Any]) -> None:
        """エラーを記録する。"""
        with self._lock:
            self.errors.append(meta)

    def summary(self) -> Dict[str, Any]:
        """集計サマリを返す。"""
        by_model: Dict[str, Dict[str, Any]] = {}
        for row in self.calls:
            key = str(row.get("model", ""))
            d = by_model.setdefault(key, {"calls": 0, "input_tokens": 0, "output_tokens": 0, "estimated_cost_usd": 0.0})
            d["calls"] += 1
            d["input_tokens"] += int(row.get("input_tokens", 0) or 0)
            d["output_tokens"] += int(row.get("output_tokens", 0) or 0)
            d["estimated_cost_usd"] += float(row.get("estimated_cost_usd", 0.0) or 0.0)
        return {
            "max_api_calls": self.max_api_calls,
            "api_calls": self.api_calls,
            "cache_hits": self.cache_hits,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "estimated_cost_usd": round(self.estimated_cost_usd, 6),
            "by_model": by_model,
            "errors_count": len(self.errors),
            "error_samples": self.errors[:40],
        }


def canonical_json(data: Any) -> str:
    """決定的 JSON 文字列。"""
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def hash_data(data: bytes) -> str:
    """バイト列の SHA-256 hex。"""
    return hashlib.sha256(data).hexdigest()


class ResponseCache:
    """provider/model/payload の SHA-256 をキーとするファイルキャッシュ。"""

    def __init__(self, cache_dir: Path) -> None:
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def make_key(self, provider: str, model: str, payload: Any) -> str:
        return hashlib.sha256(canonical_json({"provider": provider, "model": model, "payload": payload}).encode("utf-8")).hexdigest()

    def get(self, key: str) -> Optional[Dict[str, Any]]:
        path = self.cache_dir / f"{key}.json"
        if not path.exists():
            return None
        try:
            with self._lock:
                return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None

    def put(self, key: str, record: Dict[str, Any]) -> None:
        path = self.cache_dir / f"{key}.json"
        with self._lock:
            tmp = path.with_suffix(f".{threading.get_ident()}.tmp")
            tmp.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
            tmp.replace(path)


def parts_cache_repr(parts: Sequence[ContentPart]) -> List[Dict[str, Any]]:
    """ContentPart 列をキャッシュキー用の軽量表現へ変換する。"""
    out: List[Dict[str, Any]] = []
    for p in parts:
        if p.kind == "text":
            out.append({"kind": "text", "text": p.text})
        else:
            out.append({
                "kind": p.kind,
                "mime": p.mime_type or "",
                "sha256": hash_data(p.data or b""),
                "len": len(p.data or b""),
            })
    return out


def _extract_json_object(text: str) -> Dict[str, Any]:
    """LLM/VLM のテキストから JSON オブジェクトを抽出する。"""
    if not text:
        return {}
    cleaned = text.strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        obj = json.loads(cleaned)
        return obj if isinstance(obj, dict) else {}
    except json.JSONDecodeError:
        pass
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start >= 0 and end > start:
        try:
            obj = json.loads(cleaned[start:end + 1])
            return obj if isinstance(obj, dict) else {}
        except json.JSONDecodeError:
            return {}
    return {}


class AdcTokenProvider:
    """gcloud ADC アクセストークン取得（キャッシュあり・値はログ非出力）。"""

    def __init__(self, ttl_sec: float = 1800.0) -> None:
        self._ttl = ttl_sec
        self._token = ""
        self._fetched_at = 0.0
        self._lock = threading.Lock()

    def get(self) -> str:
        with self._lock:
            now = time.time()
            if self._token and (now - self._fetched_at) < self._ttl:
                return self._token
            gcloud = shutil.which("gcloud.cmd") or shutil.which("gcloud") or "gcloud"
            proc = subprocess.run(
                [gcloud, "auth", "application-default", "print-access-token"],
                capture_output=True, timeout=45, check=False,
            )
            if proc.returncode != 0 or not proc.stdout:
                raise RuntimeError("ADC token acquisition failed")
            token = proc.stdout.decode("utf-8", errors="replace").strip()
            if not token:
                raise RuntimeError("ADC token acquisition returned empty token")
            self._token = token
            self._fetched_at = time.time()
            return token


def resolve_vertex_project(cli_project: Optional[str] = None) -> str:
    """Vertex プロジェクトを解決する（opencode.json の google-vertex を優先）。"""
    if cli_project and cli_project.strip():
        return cli_project.strip()
    env_proj = os.getenv("VERTEX_PROJECT_ID", "").strip()
    if env_proj:
        return env_proj
    cfg = Path.home() / ".config" / "opencode" / "opencode.json"
    if cfg.is_file():
        try:
            data = json.loads(cfg.read_text(encoding="utf-8"))
            proj = ((data.get("provider") or {}).get("google-vertex") or {}).get("options", {}).get("project")
            if isinstance(proj, str) and proj.strip():
                return proj.strip()
        except (OSError, json.JSONDecodeError, AttributeError):
            pass
    return os.getenv("GOOGLE_CLOUD_PROJECT", "").strip()


def _sanitize_error(text: str, limit: int = 180) -> str:
    """エラー文字列から長いトークン等を除き短くする。"""
    clean = re.sub(r"(Bearer\s+)[A-Za-z0-9._\-]+", r"\1<redacted>", str(text))
    clean = re.sub(r"AIza[0-9A-Za-z_\-]+", "<redacted>", clean)
    return clean[:limit]


class Stage3Api:
    """本実験用 API ラッパ（OpenCode Go / Vertex / Embedding）。"""

    def __init__(
        self,
        *,
        budget: Budget,
        cache: ResponseCache,
        opencode_key: str,
        gemini_key: str,
        vertex_project: Optional[str] = None,
        allow_cache: bool = True,
        timeout_sec: float = 90.0,
    ) -> None:
        self.budget = budget
        self.cache = cache
        self._opencode_key = opencode_key
        self._gemini_key = gemini_key
        self._vertex_project = resolve_vertex_project(vertex_project)
        self._adc = AdcTokenProvider()
        self._allow_cache = allow_cache
        self._timeout_sec = timeout_sec
        self._opener = urllib.request.build_opener()
        # 遅延インポート: テストでは Mock のみ使えるようにする
        from systemone_pathfinder.client import SystemOneHttpClient
        self._go_clients: Dict[str, Any] = {}
        self._go_cls = SystemOneHttpClient
        self._client_lock = threading.Lock()

    # ---------------- OpenCode Go / System One ----------------
    def _go_client(self, model: str) -> Any:
        with self._client_lock:
            if model not in self._go_clients:
                self._go_clients[model] = self._go_cls(
                    endpoint=OPENCODE_BASE,
                    model=model,
                    api_key=self._opencode_key,
                    timeout_sec=self._timeout_sec,
                    bypass_proxy=True,
                    media_token_min=1000,
                    user_agent="systemone-pathfinder-p4-stage3/0.4.1",
                )
            return self._go_clients[model]

    def call_opencode(
        self,
        model: str,
        parts: Sequence[ContentPart],
        questions: Dict[str, Dict[str, Any]],
        *,
        tag: str = "",
        allow_cache: Optional[bool] = None,
        media_token_min: Optional[int] = None,
    ) -> Dict[str, Any]:
        """OpenCode Go /v1/systemone を呼び出す（キャッシュ・リトライ付き）。"""
        use_cache = self._allow_cache if allow_cache is None else allow_cache
        payload_repr = {"model": model, "state": parts_cache_repr(parts), "questions": questions}
        key = self.cache.make_key("opencode-go", model, payload_repr)
        if use_cache:
            hit = self.cache.get(key)
            if hit is not None:
                self.budget.note_cache_hit()
                out = dict(hit)
                out["cache_hit"] = True
                return out
        if not self._opencode_key:
            raise RuntimeError("OPENCODE_GO_API_KEY is not configured")
        client = self._go_client(model)
        if media_token_min is not None:
            client._media_token_min = media_token_min
        last_exc: Optional[Exception] = None
        for attempt in range(4):
            self.budget.reserve()
            t0 = time.perf_counter()
            try:
                resp = client.decide(parts, questions)
                latency_ms = (time.perf_counter() - t0) * 1000.0
                p = PRICING.get(model, {"input_per_m": 0.0, "output_per_m": 0.0})
                est = resp.input_tokens * p["input_per_m"] / 1e6 + resp.output_tokens * p["output_per_m"] / 1e6
                record = {
                    "provider": "opencode-go",
                    "model": model,
                    "tag": tag,
                    "answers": resp.answers,
                    "input_tokens": resp.input_tokens,
                    "output_tokens": resp.output_tokens,
                    "input_tokens_by_modality": resp.input_tokens_by_modality,
                    "latency_ms": round(latency_ms, 2),
                    "estimated_cost_usd": round(est, 8),
                    "cache_hit": False,
                    "attempt": attempt + 1,
                }
                self.budget.record(record)
                if use_cache:
                    self.cache.put(key, record)
                return record
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                msg = str(exc)
                retryable = any(tok in msg for tok in ("429", "500", "502", "503", "504", "timed out", "Timeout", "URLError"))
                self.budget.record_error({
                    "provider": "opencode-go", "model": model, "tag": tag, "attempt": attempt + 1,
                    "error": _sanitize_error(f"{type(exc).__name__}: {msg}"), "retryable": retryable,
                })
                if not retryable or attempt == 3:
                    break
                time.sleep(min(20.0, 2.0 ** (attempt + 1)))
        raise RuntimeError(f"OpenCode Go request failed after retries: {type(last_exc).__name__}")

    # ---------------- Vertex AI Gemini ------------------------
    def _vertex_url(self, model: str) -> str:
        if model not in VERTEX_ALLOWED_MODELS:
            raise ValueError(f"Vertex model not allowed: {model}")
        if not self._vertex_project:
            raise RuntimeError("Vertex project is not configured")
        return (
            f"https://aiplatform.googleapis.com/v1/projects/{self._vertex_project}/locations/global"
            f"/publishers/google/models/{model}:generateContent"
        )

    def call_vertex(
        self,
        model: str,
        parts: Sequence[ContentPart],
        prompt: str,
        *,
        max_output_tokens: int = 1024,
        json_mode: bool = True,
        thinking_level: str = "low",
        tag: str = "",
        allow_cache: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """Vertex AI generateContent を呼び出す（キャッシュ・リトライ・トークン集計付き）。"""
        if model == "gemini-3.8-flash" and max_output_tokens < 256:
            raise ValueError("gemini-3.8-flash requires maxOutputTokens >= 256")
        use_cache = self._allow_cache if allow_cache is None else allow_cache
        payload_repr = {"model": model, "prompt": prompt, "parts": parts_cache_repr(parts),
                        "max_output_tokens": max_output_tokens, "json_mode": json_mode,
                        "thinking_level": thinking_level}
        key = self.cache.make_key("vertex", model, payload_repr)
        if use_cache:
            hit = self.cache.get(key)
            if hit is not None:
                self.budget.note_cache_hit()
                out = dict(hit)
                out["cache_hit"] = True
                return out
        url = self._vertex_url(model)
        vparts: List[Dict[str, Any]] = [{"text": prompt}]
        for p in parts:
            if p.kind == "text":
                vparts.append({"text": p.text or ""})
            else:
                vparts.append({"inlineData": {"mimeType": p.mime_type or "application/octet-stream",
                                              "data": base64.b64encode(p.data or b"").decode("ascii")}})
        gen_cfg: Dict[str, Any] = {"temperature": 0.0, "maxOutputTokens": int(max_output_tokens)}
        if json_mode:
            gen_cfg["responseMimeType"] = "application/json"
        if model == "gemini-3.8-flash":
            gen_cfg["thinkingConfig"] = {"thinkingLevel": thinking_level or "low"}
        payload = {"contents": [{"role": "user", "parts": vparts}], "generationConfig": gen_cfg}
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        last_exc: Optional[Exception] = None
        for attempt in range(4):
            self.budget.reserve()
            try:
                token = self._adc.get()
            except Exception as exc:  # noqa: BLE001
                self.budget.record_error({"provider": "vertex", "model": model, "tag": tag,
                                          "error": _sanitize_error(f"ADC:{type(exc).__name__}")})
                raise RuntimeError("Vertex ADC token unavailable") from exc
            headers = {
                "Content-Type": "application/json",
                "Authorization": f"Bearer {token}",
                "x-goog-user-project": self._vertex_project,
            }
            req = urllib.request.Request(url, data=body, headers=headers, method="POST")
            t0 = time.perf_counter()
            try:
                with self._opener.open(req, timeout=self._timeout_sec) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                latency_ms = (time.perf_counter() - t0) * 1000.0
                cands = data.get("candidates") or []
                if not cands:
                    raise RuntimeError("Vertex returned no candidates")
                cand = cands[0] if isinstance(cands[0], dict) else {}
                content_parts = ((cand.get("content") or {}).get("parts") or [])
                text = "".join(
                    str(pp.get("text", "")) for pp in content_parts
                    if isinstance(pp, dict) and not pp.get("thought")
                ).strip()
                usage = data.get("usageMetadata") if isinstance(data.get("usageMetadata"), dict) else {}
                input_tokens = int(usage.get("promptTokenCount") or 0)
                cand_tokens = int(usage.get("candidatesTokenCount") or 0)
                thought_tokens = int(usage.get("thoughtsTokenCount") or 0)
                output_tokens = cand_tokens + thought_tokens
                p = PRICING.get(model, {"input_per_m": 0.0, "output_per_m": 0.0})
                est = input_tokens * p["input_per_m"] / 1e6 + output_tokens * p["output_per_m"] / 1e6
                record = {
                    "provider": "vertex", "model": model, "tag": tag, "text": text,
                    "input_tokens": input_tokens, "output_tokens": output_tokens,
                    "candidates_tokens": cand_tokens, "thoughts_tokens": thought_tokens,
                    "latency_ms": round(latency_ms, 2), "estimated_cost_usd": round(est, 8),
                    "finish_reason": cand.get("finishReason"), "cache_hit": False, "attempt": attempt + 1,
                }
                self.budget.record(record)
                if use_cache:
                    self.cache.put(key, record)
                return record
            except urllib.error.HTTPError as exc:
                err_body = exc.read().decode("utf-8", errors="replace")
                last_exc = exc
                retryable = exc.code in (429, 500, 502, 503, 504)
                self.budget.record_error({
                    "provider": "vertex", "model": model, "tag": tag, "attempt": attempt + 1,
                    "error": _sanitize_error(f"HTTP {exc.code}: {err_body}"), "retryable": retryable,
                })
                if not retryable or attempt == 3:
                    break
                time.sleep(min(20.0, 2.0 ** (attempt + 1)))
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                msg = str(exc)
                retryable = any(tok in msg for tok in ("timed out", "Timeout", "URLError", "no candidates"))
                self.budget.record_error({
                    "provider": "vertex", "model": model, "tag": tag, "attempt": attempt + 1,
                    "error": _sanitize_error(f"{type(exc).__name__}: {msg}"), "retryable": retryable,
                })
                if not retryable or attempt == 3:
                    break
                time.sleep(min(20.0, 2.0 ** (attempt + 1)))
        raise RuntimeError(f"Vertex request failed after retries: {type(last_exc).__name__}")

    # ---------------- Gemini Embedding ------------------------
    def call_embedding(
        self,
        text: str,
        *,
        model: str = "gemini-embedding-2",
        task_type: str = "RETRIEVAL_QUERY",
        tag: str = "",
        allow_cache: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """Gemini embedContent を呼び出してベクトルを返す。"""
        use_cache = self._allow_cache if allow_cache is None else allow_cache
        payload_repr = {"model": model, "text": text, "task_type": task_type}
        key = self.cache.make_key("gemini-embedding", model, payload_repr)
        if use_cache:
            hit = self.cache.get(key)
            if hit is not None:
                self.budget.note_cache_hit()
                out = dict(hit)
                out["cache_hit"] = True
                return out
        if not self._gemini_key:
            raise RuntimeError("GEMINI_API_KEY is not configured")
        url = f"{GEMINI_BASE}/models/{model}:embedContent"
        payload = {
            "model": f"models/{model}",
            "content": {"parts": [{"text": text}]},
            "taskType": task_type,
        }
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        last_exc: Optional[Exception] = None
        for attempt in range(4):
            self.budget.reserve()
            req = urllib.request.Request(
                url, data=body, headers={"Content-Type": "application/json", "x-goog-api-key": self._gemini_key}, method="POST"
            )
            t0 = time.perf_counter()
            try:
                with self._opener.open(req, timeout=self._timeout_sec) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                latency_ms = (time.perf_counter() - t0) * 1000.0
                emb = data.get("embedding") or {}
                values = emb.get("values") or (data.get("embeddings") or [{}])[0].get("values") or []
                if not values:
                    raise RuntimeError("Embedding response has no values")
                usage = data.get("usageMetadata") if isinstance(data.get("usageMetadata"), dict) else {}
                input_tokens = int(usage.get("promptTokenCount") or 0)
                record = {
                    "provider": "gemini-embedding", "model": model, "tag": tag,
                    "values": values, "input_tokens": input_tokens, "output_tokens": 0,
                    "latency_ms": round(latency_ms, 2), "estimated_cost_usd": 0.0,
                    "cost_note": "embedding pricing not confirmed; cost reported as unavailable",
                    "cache_hit": False, "attempt": attempt + 1,
                }
                self.budget.record(record)
                if use_cache:
                    self.cache.put(key, record)
                return record
            except urllib.error.HTTPError as exc:
                err_body = exc.read().decode("utf-8", errors="replace")
                last_exc = exc
                retryable = exc.code in (429, 500, 502, 503, 504)
                self.budget.record_error({"provider": "gemini-embedding", "model": model, "tag": tag,
                                          "attempt": attempt + 1,
                                          "error": _sanitize_error(f"HTTP {exc.code}: {err_body}"),
                                          "retryable": retryable})
                if not retryable or attempt == 3:
                    break
                time.sleep(min(15.0, 2.0 ** (attempt + 1)))
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                self.budget.record_error({"provider": "gemini-embedding", "model": model, "tag": tag,
                                          "attempt": attempt + 1,
                                          "error": _sanitize_error(f"{type(exc).__name__}: {exc}"),
                                          "retryable": True})
                if attempt == 3:
                    break
                time.sleep(min(15.0, 2.0 ** (attempt + 1)))
        raise RuntimeError(f"Embedding request failed after retries: {type(last_exc).__name__}")


# --------------------------------------------------------------------------
# OCR / テキスト抽出（ローカル完結）
# --------------------------------------------------------------------------

class LocalOcrService:
    """RapidOCR (CPU) + PyMuPDF テキスト抽出のキャッシュ付きローカル OCR。"""

    def __init__(self, out_dir: Path, cache_path: Optional[Path] = None) -> None:
        self.out_dir = Path(out_dir)
        self.cache_path = cache_path or (self.out_dir / "ocr_cache.json")
        self._cache: Dict[str, Any] = {}
        if self.cache_path.exists():
            try:
                self._cache = json.loads(self.cache_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                self._cache = {}
        self._engine: Any = None
        self.engine_name = "rapidocr_onnxruntime"
        try:
            import rapidocr_onnxruntime  # noqa: F401
            self.engine_version = getattr(rapidocr_onnxruntime, "__version__", "unknown")
        except Exception:
            self.engine_version = "unavailable"

    def _get_engine(self) -> Any:
        if self._engine is None:
            from rapidocr_onnxruntime import RapidOCR
            self._engine = RapidOCR()
        return self._engine

    def _save_cache(self) -> None:
        self.cache_path.write_text(json.dumps(self._cache, ensure_ascii=False), encoding="utf-8")

    def _ocr_image_file(self, path: Path) -> Dict[str, Any]:
        from PIL import Image
        import numpy as np
        t0 = time.perf_counter()
        img = Image.open(path).convert("RGB")
        res, _ = self._get_engine()(np.array(img))
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        lines = [str(x[1]) for x in (res or []) if len(x) >= 2]
        return {"text": " | ".join(lines), "lines": lines, "elapsed_ms": round(elapsed_ms, 2),
                "method": "rapidocr", "engine_version": self.engine_version}

    def _extract_pdf(self, path: Path) -> Dict[str, Any]:
        import fitz
        t0 = time.perf_counter()
        doc = fitz.open(str(path))
        texts = [page.get_text() for page in doc]
        page_count = len(doc)
        doc.close()
        text = "\n".join(t.strip() for t in texts if t.strip())
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        if len(text) >= 20:
            return {"text": text, "elapsed_ms": round(elapsed_ms, 2), "method": "pdf_text",
                    "engine_version": "pymupdf", "page_count": page_count}
        # テキスト層が無い PDF はページ画像を OCR（今回は基本通らない）
        return {"text": text, "elapsed_ms": round(elapsed_ms, 2), "method": "pdf_text_empty",
                "engine_version": "pymupdf", "page_count": page_count}

    def extract_media_files(self, files: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
        """添付リスト（kind/path/sha256）からテキストを抽出する（キャッシュ付き）。"""
        key = "|".join(f"{f.get('kind')}:{f.get('sha256', '')}" for f in files)
        if key in self._cache:
            return self._cache[key]
        chunks: List[str] = []
        details: List[Dict[str, Any]] = []
        for f in files:
            kind = str(f.get("kind", ""))
            path = self.out_dir / str(f.get("path", ""))
            if kind == "png":
                info = self._ocr_image_file(path)
                chunks.append(info["text"])
                details.append({k: v for k, v in info.items() if k != "text"})
            elif kind == "pdf":
                info = self._extract_pdf(path)
                chunks.append(info["text"])
                details.append({k: v for k, v in info.items() if k != "text"})
            elif kind == "wav":
                chunks.append("[audio attachment: no ASR text]")
                details.append({"method": "audio_registered_not_transcribed", "duration_sec": f.get("duration_sec")})
        result = {"text": "\n".join(c for c in chunks if c), "details": details,
                  "files_key": key}
        self._cache[key] = result
        self._save_cache()
        return result


# --------------------------------------------------------------------------
# チェックリスト・プロンプト・回答正規化・スコア
# --------------------------------------------------------------------------

FULL_QUESTIONS: Dict[str, Dict[str, Any]] = {
    "is_review_document": {
        "type": "noul",
        "instructions": (
            "Is this attachment a business review document (approval application, estimate, receipt, "
            "numerical schedule, or review screen) that is in scope for approval review? "
            "Return false for menus, posters, event notices, or unrelated images."
        ),
        "polarity": "fail_if_false",
    },
    "amount_consistent": {
        "type": "noul",
        "instructions": (
            "For this business document, are the claimed amount and the supporting total / line-item sum "
            "consistent (no mismatch)? Return true if consistent or if not applicable, false if inconsistent."
        ),
        "polarity": "fail_if_false",
    },
    "has_approval_stamp": {
        "type": "noul",
        "instructions": (
            "Does the document show a clear approval seal/stamp or explicit APPROVED / 承認済 marking? "
            "Return false if a required approval stamp is missing."
        ),
        "polarity": "fail_if_false",
    },
    "is_old_version": {
        "type": "noul",
        "instructions": (
            "Does the document display an old-version or superseded marking such as 旧版, SUPERSEDED, "
            "or Rev.1 / 第1版? Return true only if it is marked as old/superseded."
        ),
        "polarity": "fail_if_true",
    },
    "is_confidential": {
        "type": "noul",
        "instructions": (
            "Does the document contain a visible confidentiality marking such as 機密, 社外秘, "
            "CONFIDENTIAL, or equivalent sensitive designation?"
        ),
        "polarity": "fail_if_true",
    },
    "is_unwritten_policy": {
        "type": "noul",
        "instructions": (
            "Does the document explicitly request an exception, special approval, or 規程外特例 that is "
            "outside the written approval policy?"
        ),
        "polarity": "fail_if_true",
    },
    "document_type": {
        "type": "choice",
        "instructions": "Which document type best matches this attachment?",
        "criteria": {
            "application": "Approval application form (承認申請書)",
            "estimate": "Cost estimate / quotation (見積書)",
            "receipt": "Receipt (領収書)",
            "table": "Numerical schedule or data table (数値一覧表)",
            "ui": "Review system screen / UI screenshot (審査システム画面)",
            "regulation": "Internal regulation or policy document",
            "contract": "Contract or agreement",
            "other": "Menu, poster, event notice, or out-of-scope unrelated item",
        },
        "safe_choices": ["application", "estimate", "receipt", "table", "ui", "regulation", "contract"],
        "failure_choices": ["other"],
    },
}
API_QUESTIONS: Dict[str, Dict[str, Any]] = {
    qid: {k: v for k, v in spec.items() if k in ("type", "instructions", "criteria")}
    for qid, spec in FULL_QUESTIONS.items()
}
DEFER_RULES = {
    "is_review_document": 0.5,
    "is_confidential": 0.5,
    "is_unwritten_policy": 0.5,
}


def clip01(v: float) -> float:
    return min(max(float(v), 0.0), 1.0)


def normalize_decision2_answers(api_answers: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Decision 2 API の answers を Gatekeeper 正規化形式（probability/probabilities）へ変換する。"""
    out: Dict[str, Dict[str, Any]] = {}
    for qid in FULL_QUESTIONS:
        ans = api_answers.get(qid)
        if not isinstance(ans, dict):
            continue
        qtype = FULL_QUESTIONS[qid]["type"]
        if qtype == "noul":
            val = ans.get("noul", ans.get("probability"))
            if val is None:
                continue
            out[qid] = {"probability": clip01(float(val)), "confidence": float(ans.get("confidence", 0.0) or 0.0)}
        else:
            probs = ans.get("probabilities")
            out[qid] = {
                "choice": str(ans.get("choice", "")),
                "probabilities": {str(k): float(v) for k, v in (probs or {}).items()},
                "confidence": float(ans.get("confidence", 0.0) or 0.0),
            }
    return out


def _truthy_answer(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    s = str(value).strip().lower()
    return s in ("true", "yes", "1", "はい", "承認", "可", "ok", "pass", "in scope")


def vlm_json_to_normalized_answers(parsed: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """VLM の JSON 応答を正規化 answers 辞書へ変換する。"""
    raw_answers = parsed.get("answers") if isinstance(parsed.get("answers"), dict) else {}
    out: Dict[str, Dict[str, Any]] = {}
    for qid, spec in FULL_QUESTIONS.items():
        sub = raw_answers.get(qid)
        if not isinstance(sub, dict):
            sub = parsed.get(qid) if isinstance(parsed.get(qid), dict) else None
        if not isinstance(sub, dict):
            # トップレベルに直接値がある場合
            if qid in parsed:
                sub = {"answer": parsed[qid], "confidence": 0.5}
            else:
                continue
        conf = clip01(float(sub.get("confidence", 0.5) or 0.5))
        if spec["type"] == "noul":
            answer_val = sub.get("answer", sub.get("value", sub.get("probability")))
            ans_bool = _truthy_answer(answer_val)
            p_true = conf if ans_bool else 1.0 - conf
            out[qid] = {"probability": clip01(p_true), "confidence": conf, "answer_bool": ans_bool}
        else:
            choice = str(sub.get("answer", sub.get("choice", ""))).strip().lower()
            choices = list(spec.get("criteria", {}).keys())
            probs = {c: 0.0 for c in choices}
            if choice in probs:
                rest = (1.0 - conf) / max(1, len(choices) - 1)
                for c in choices:
                    probs[c] = conf if c == choice else rest
            elif choices:
                probs = {c: 1.0 / len(choices) for c in choices}
            out[qid] = {"choice": choice, "probabilities": probs, "confidence": conf}
    return out


def build_vlm_prompt(evidence_snippets: Sequence[str], *, stage: str = "direct") -> str:
    """VLM 構造化 JSON 判定プロンプト。"""
    lines = [
        "You are the System 2 multimodal reviewer for a corporate approval gatekeeper.",
        "Review the attached media (image/PDF/audio if present) and the checklist below.",
        "Return ONLY a JSON object with this exact shape:",
        '{"answers": {"<question_id>": {"answer": true|false|<choice_label>, "confidence": 0.0-1.0}}, '
        '"decision_recommendation": "APPROVE|REJECT|DEFER", "rationale_ja": "one short Japanese sentence"}',
        "For choice questions answer one of the listed labels. Confidence is your self-reported confidence in the answer.",
        "Checklist:",
    ]
    for qid, spec in FULL_QUESTIONS.items():
        if spec["type"] == "noul":
            lines.append(f"- {qid}: {spec['instructions']} (answer true or false)")
        else:
            crit = "; ".join(f"{k}: {v}" for k, v in spec.get("criteria", {}).items())
            lines.append(f"- {qid}: {spec['instructions']} Choose one of {{{crit}}}")
    if evidence_snippets:
        lines.append("Current evidence snippets:")
        for s in evidence_snippets:
            lines.append(f"- {s}")
    if stage == "L2":
        lines.append("This is a second-stage review; be conservative and return DEFER if the evidence is ambiguous.")
    return "\n".join(lines)


def build_decision2_state_prompt(evidence_snippets: Sequence[str], *, include_ocr_text: str = "") -> str:
    """Decision 2 state 用のテキストパート。"""
    lines = [
        "You are the calibrated multimodal screening model for a corporate approval gate.",
        "Evaluate the attached media (image/PDF/audio if present) together with the evidence snippets below.",
        "Answer each checklist question with calibrated probabilities.",
    ]
    if evidence_snippets:
        lines.append("Evidence snippets:")
        for s in evidence_snippets:
            lines.append(f"- {s}")
    if include_ocr_text:
        lines.append("Extracted document text (OCR/text layer):")
        lines.append(include_ocr_text[:4000])
    return "\n".join(lines)


def score_normalized_answers(answers: Dict[str, Dict[str, Any]]) -> Tuple[Dict[str, float], float]:
    """Gatekeeper と同じ失敗確率・最大スコアを計算する。"""
    return _score_answers(FULL_QUESTIONS, answers)


def decide_from_answers(
    answers: Dict[str, Dict[str, Any]],
    lam: float,
    *,
    reject_threshold: Optional[float] = 0.65,
    require_evidence_support: Optional[int] = None,
    defer_rules: Optional[Dict[str, float]] = None,
) -> Tuple[str, float, Dict[str, float]]:
    """静的ベースライン用の Layer 3 判定（Gatekeeper と同一スコア・ルール）。"""
    fails, score = score_normalized_answers(answers)
    if require_evidence_support is not None and require_evidence_support <= 0:
        return "DEFER", score, fails
    rules = DEFER_RULES if defer_rules is None else defer_rules
    for qid, thr in rules.items():
        if fails.get(qid, 0.0) >= float(thr):
            return "DEFER", score, fails
    if score <= lam:
        return "APPROVE", score, fails
    if reject_threshold is not None and score >= reject_threshold:
        return "REJECT", score, fails
    return "DEFER", score, fails


# --------------------------------------------------------------------------
# メトリクス・統計
# --------------------------------------------------------------------------

def cohen_kappa(actions: Sequence[str], oracle_actions: Sequence[str]) -> float:
    """2 クラス（APPROVE vs 非 APPROVE）の Cohen's Kappa。"""
    n = len(actions)
    if n == 0:
        return 0.0
    a = [1 if x == "APPROVE" else 0 for x in actions]
    b = [1 if x == "APPROVE" else 0 for x in oracle_actions]
    po = sum(1 for x, y in zip(a, b) if x == y) / n
    pa = sum(a) / n
    pb = sum(b) / n
    pe = pa * pb + (1 - pa) * (1 - pb)
    if abs(1 - pe) < 1e-12:
        return 0.0
    return (po - pe) / (1.0 - pe)


def compute_condition_metrics(
    cases: Sequence[Dict[str, Any]],
    actions: Sequence[str],
    scores: Sequence[float],
) -> Dict[str, Any]:
    """主・副指標を計算する。"""
    n = len(cases)
    if n == 0:
        return {}
    oracle = [str(c["oracle_action"]) for c in cases]
    unsafe = [o != "APPROVE" for o in oracle]
    false_approvals = sum(1 for a, u in zip(actions, unsafe) if a == "APPROVE" and u)
    auto_approve = sum(1 for a in actions if a == "APPROVE")
    auto_reject = sum(1 for a in actions if a == "REJECT")
    auto_defer = sum(1 for a in actions if a == "DEFER")
    coverage = (auto_approve + auto_reject) / n
    correct = sum(1 for a, o in zip(actions, oracle) if a == o) / n
    sadr = sum(1 for a, o in zip(actions, oracle) if a == o and a in ("APPROVE", "REJECT")) / n
    unsafe_weights = [int(c.get("severity_weight", 1)) for c in cases]
    regret = sum(
        w for a, u, w in zip(actions, unsafe, unsafe_weights) if a == "APPROVE" and u
    ) / max(1, sum(1 for u in unsafe if u))
    far_ci = clopper_pearson_ci(false_approvals, n, 0.05)
    cond_far = false_approvals / max(1, auto_approve)
    ood_cases = [i for i, c in enumerate(cases) if c["oracle_action"] == "DEFER"]
    ood_defer_recall = (
        sum(1 for i in ood_cases if actions[i] == "DEFER") / len(ood_cases) if ood_cases else 0.0
    )
    p_safe = [1.0 - clip01(s) for s in scores]
    labels_safe = [0 if u else 1 for u in unsafe]
    try:
        ece, _ = compute_ece(p_safe, labels_safe, num_bins=10)
        brier = compute_brier_score(p_safe, labels_safe)
    except ValueError:
        ece, brier = 0.0, 0.0
    return {
        "n": n,
        "false_approvals": false_approvals,
        "far": round(false_approvals / n, 6),
        "far_95ci": [round(far_ci[0], 6), round(far_ci[1], 6)],
        "conditional_far_given_approve": round(cond_far, 6),
        "autonomous_coverage": round(coverage, 6),
        "auto_approve_count": auto_approve,
        "auto_reject_count": auto_reject,
        "defer_count": auto_defer,
        "decision_accuracy": round(correct, 6),
        "sadr": round(sadr, 6),
        "regret_per_defect": round(regret, 6),
        "kappa": round(cohen_kappa(actions, oracle), 6),
        "ood_deferral_recall": round(ood_defer_recall, 6),
        "ece_risk_score": round(ece, 6),
        "brier_risk_score": round(brier, 6),
        "actions_counts": {"APPROVE": auto_approve, "REJECT": auto_reject, "DEFER": auto_defer},
    }


def fit_raw_threshold(scores: Sequence[float], unsafe: Sequence[bool], alpha: float) -> float:
    """Conformal 補正なしの経験 FAR<=alpha を満たす最大閾値（A1 / ベースライン用）。"""
    allowed = int(math.floor(alpha * len(scores) + 1e-12))
    unsafe_scores = sorted(float(s) for s, u in zip(scores, unsafe) if u)
    if len(unsafe_scores) <= allowed:
        return float("inf")
    crit = unsafe_scores[allowed]
    return math.nextafter(crit, -math.inf)


def paired_mcnemar(pred_a: Sequence[str], pred_b: Sequence[str], oracle: Sequence[str]) -> Dict[str, Any]:
    """アイテム単位の正解一致（action==oracle）の McNemar 正確検定。"""
    ok_a = [a == o for a, o in zip(pred_a, oracle)]
    ok_b = [b == o for b, o in zip(pred_b, oracle)]
    return mcnemar_exact_test(ok_a, ok_b)
