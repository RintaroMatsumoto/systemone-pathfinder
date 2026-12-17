# -*- coding: utf-8 -*-
"""Paper 5 Stage 3: 本実験ハーネス用 API クライアント・キャッシュ・OCR・統計補助。

秘密情報の取り扱い:
- API キーは環境変数または実行時引数ファイルからのみ読み込み、コード・ログ・JSON へ出力しない。
- Vertex プロジェクト ID・ADC トークン・API キーはエラー文字列から必ずサニタイズする。
- 使用許可モデルのみ: OpenCode Go `gemini-decision-2` / `gpt-6-luna-decision`、
  Vertex `gemini-3.8-flash` / `gemini-3.5-flash-lite` / `gemini-embedding-2`（Pro 等は禁止）。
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
from typing import Any, Dict, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from systemone_pathfinder.client import (  # noqa: E402
    ContentPart,
    StateInput,
    SystemOneResponse,
    normalize_state_parts,
)
from systemone_pathfinder.config import load_dotenv  # noqa: E402
from systemone_pathfinder.stats import (  # noqa: E402
    clopper_pearson_ci,
    mcnemar_exact_test,
    wilcoxon_signed_rank_test,
)

OPENCODE_BASE = "https://opencode.ai/inference/go/systemone"
GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta"
OPENCODE_ALLOWED_MODELS = ("gemini-decision-2", "gpt-6-luna-decision")
VERTEX_ALLOWED_MODELS = ("gemini-3.5-flash-lite", "gemini-3.8-flash")
EMBEDDING_MODEL = "gemini-embedding-2"
PRICING: Dict[str, Dict[str, float]] = {
    "gemini-decision-2": {"input_per_m": 0.10, "output_per_m": 0.0},
    "gpt-6-luna-decision": {"input_per_m": 0.0, "output_per_m": 0.0},
    "gemini-3.5-flash-lite": {"input_per_m": 0.10, "output_per_m": 0.40},
    "gemini-3.8-flash": {"input_per_m": 0.75, "output_per_m": 3.75},
    "gemini-embedding-2": {"input_per_m": 0.0, "output_per_m": 0.0},  # 単価未確定（未取得として 0 計上）
}


class BudgetExceeded(RuntimeError):
    """max_api_calls 上限超過。"""


class MediaEmbeddingUnsupported(RuntimeError):
    """gemini-embedding-2 のマルチモーダル埋め込みが API 仕様上利用できない。"""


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
        """API 呼び出し記録を追加し集計する。"""
        with self._lock:
            self.calls.append(row)
            self.input_tokens += int(row.get("input_tokens", 0) or 0)
            self.output_tokens += int(row.get("output_tokens", 0) or 0)
            self.estimated_cost_usd += float(row.get("estimated_cost_usd", 0.0) or 0.0)

    def record_error(self, meta: Dict[str, Any]) -> None:
        """サニタイズ済みエラーを記録する。"""
        with self._lock:
            self.errors.append(meta)

    def summary(self) -> Dict[str, Any]:
        """モデル別・合計の集計サマリを返す。"""
        by_model: Dict[str, Dict[str, Any]] = {}
        for row in self.calls:
            key = str(row.get("model", ""))
            d = by_model.setdefault(key, {"calls": 0, "input_tokens": 0, "output_tokens": 0, "estimated_cost_usd": 0.0})
            d["calls"] += 1
            d["input_tokens"] += int(row.get("input_tokens", 0) or 0)
            d["output_tokens"] += int(row.get("output_tokens", 0) or 0)
            d["estimated_cost_usd"] += float(row.get("estimated_cost_usd", 0.0) or 0.0)
        for d in by_model.values():
            d["estimated_cost_usd"] = round(d["estimated_cost_usd"], 6)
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
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def hash_data(data: bytes) -> str:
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
        path = self.cache_dir / f"{key[:2]}" / f"{key}.json"
        if not path.exists():
            return None
        try:
            with self._lock:
                return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None

    def put(self, key: str, record: Dict[str, Any]) -> None:
        path = self.cache_dir / f"{key[:2]}" / f"{key}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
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


def parse_json_object(text: str) -> Dict[str, Any]:
    """VLM のテキスト応答から JSON オブジェクトを抽出する。"""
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
            obj = json.loads(cleaned[start : end + 1])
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


def sanitize_error(text: str, limit: int = 200, *, project: str = "") -> str:
    """エラー文字列から API キー・Bearer トークン・プロジェクト ID を除去して切り詰める。"""
    clean = str(text)
    if project:
        clean = clean.replace(project, "<project>")
    clean = re.sub(r"projects/[^/\s\"']+", "projects/<project>", clean)
    clean = re.sub(r"(Bearer\s+)[A-Za-z0-9._\-]+", r"\1<redacted>", clean)
    # Google API キー接頭辞はソースにリテラル記載せず連結で構築（秘密スキャン対策）
    clean = re.sub(r"AI" + r"za[0-9A-Za-z_\-]+", "<redacted>", clean)
    clean = re.sub(r"(key=)[A-Za-z0-9_\-]+", r"\1<redacted>", clean)
    return clean[:limit]


class Stage3Api:
    """本実験用 API ラッパ（OpenCode Go / Vertex Gemini / Gemini Embedding）。"""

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
        self._embedding_lock = threading.Lock()
        self._embedding_last_ts = 0.0
        self._embedding_min_interval_sec = 0.8
        self._opencode_lock = threading.Lock()
        self._opencode_last_ts = 0.0
        self._opencode_min_interval_sec = 0.35
        from systemone_pathfinder.client import SystemOneHttpClient
        self._go_clients: Dict[str, Any] = {}
        self._go_cls = SystemOneHttpClient
        self._client_lock = threading.Lock()

    # ---------------- OpenCode Go / System One ----------------
    def _go_client(self, model: str) -> Any:
        if model not in OPENCODE_ALLOWED_MODELS:
            raise ValueError(f"OpenCode Go model not allowed: {model}")
        with self._client_lock:
            if model not in self._go_clients:
                self._go_clients[model] = self._go_cls(
                    endpoint=OPENCODE_BASE,
                    model=model,
                    api_key=self._opencode_key,
                    timeout_sec=self._timeout_sec,
                    bypass_proxy=True,
                    media_token_min=1000,
                    user_agent="systemone-pathfinder-p5-stage3/0.6.0",
                )
            return self._go_clients[model]

    def call_opencode(
        self,
        model: str,
        state: StateInput,
        questions: Dict[str, Dict[str, Any]],
        *,
        tag: str = "",
        allow_cache: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """OpenCode Go /v1/systemone を呼び出す（キャッシュ・429 バックオフ・集計付き）。"""
        if model not in OPENCODE_ALLOWED_MODELS:
            raise ValueError(f"OpenCode Go model not allowed: {model}")
        parts = normalize_state_parts(state)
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
        last_exc: Optional[Exception] = None
        for attempt in range(5):
            self.budget.reserve()
            t0 = time.perf_counter()
            try:
                with self._opencode_lock:
                    gap = self._opencode_min_interval_sec - (time.time() - self._opencode_last_ts)
                    if gap > 0:
                        time.sleep(gap)
                    self._opencode_last_ts = time.time()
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
                    "error": sanitize_error(f"{type(exc).__name__}: {msg}"), "retryable": retryable,
                })
                if not retryable or attempt == 4:
                    break
                time.sleep(min(25.0, 2.0 ** (attempt + 1)))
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
        """Vertex AI generateContent を呼び出す（キャッシュ・429 バックオフ・集計付き）。"""
        if model == "gemini-3.8-flash" and max_output_tokens < 256:
            raise ValueError("gemini-3.8-flash requires maxOutputTokens >= 256")
        use_cache = self._allow_cache if allow_cache is None else allow_cache
        payload_repr = {
            "model": model, "prompt": prompt, "parts": parts_cache_repr(parts),
            "max_output_tokens": max_output_tokens, "json_mode": json_mode,
            "thinking_level": thinking_level,
        }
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
            elif p.kind in ("image", "pdf", "video"):
                default_mime = "image/png" if p.kind == "image" else ("application/pdf" if p.kind == "pdf" else "video/mp4")
                vparts.append({"inlineData": {"mimeType": p.mime_type or default_mime,
                                              "data": base64.b64encode(p.data or b"").decode("ascii")}})
            else:
                raise ValueError(f"Unsupported media kind for Vertex VLM: {p.kind}")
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
                                          "error": sanitize_error(f"ADC:{type(exc).__name__}", project=self._vertex_project)})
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
                    "error": sanitize_error(f"HTTP {exc.code}: {err_body}", project=self._vertex_project),
                    "retryable": retryable,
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
                    "error": sanitize_error(f"{type(exc).__name__}: {msg}", project=self._vertex_project),
                    "retryable": retryable,
                })
                if not retryable or attempt == 3:
                    break
                time.sleep(min(20.0, 2.0 ** (attempt + 1)))
        raise RuntimeError(f"Vertex request failed after retries: {type(last_exc).__name__}")

    # ---------------- Gemini Embedding ------------------------
    def _embedding_request(
        self, payload: Dict[str, Any], *, tag: str, cache_key: str, use_cache: bool, media_request: bool = False
    ) -> Dict[str, Any]:
        url = f"{GEMINI_BASE}/models/{EMBEDDING_MODEL}:embedContent"
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        last_exc: Optional[Exception] = None
        for attempt in range(6):
            self.budget.reserve()
            req = urllib.request.Request(
                url, data=body,
                headers={"Content-Type": "application/json", "x-goog-api-key": self._gemini_key},
                method="POST",
            )
            t0 = time.perf_counter()
            try:
                # 429 レート制限を避けるため埋め込み呼び出しは直列化・最小間隔を空ける
                with self._embedding_lock:
                    gap = self._embedding_min_interval_sec - (time.time() - self._embedding_last_ts)
                    if gap > 0:
                        time.sleep(gap)
                    self._embedding_last_ts = time.time()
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
                    "provider": "gemini-embedding", "model": EMBEDDING_MODEL, "tag": tag,
                    "values": values, "input_tokens": input_tokens, "output_tokens": 0,
                    "latency_ms": round(latency_ms, 2), "estimated_cost_usd": 0.0,
                    "cost_note": "embedding pricing not confirmed; cost reported as unavailable",
                    "cache_hit": False, "attempt": attempt + 1,
                }
                self.budget.record(record)
                if use_cache:
                    self.cache.put(cache_key, record)
                return record
            except urllib.error.HTTPError as exc:
                err_body = exc.read().decode("utf-8", errors="replace")
                last_exc = exc
                retryable = exc.code in (429, 500, 502, 503, 504)
                retry_after = 0.0
                ra_header = exc.headers.get("Retry-After") if getattr(exc, "headers", None) is not None else None
                if ra_header:
                    try:
                        retry_after = float(ra_header)
                    except (TypeError, ValueError):
                        retry_after = 0.0
                if retry_after <= 0.0:
                    m = re.search(r"retry in ([0-9]+(?:\.[0-9]+)?)\s*s", err_body, re.IGNORECASE)
                    if m:
                        retry_after = float(m.group(1))
                self.budget.record_error({
                    "provider": "gemini-embedding", "model": EMBEDDING_MODEL, "tag": tag,
                    "attempt": attempt + 1,
                    "error": sanitize_error(f"HTTP {exc.code}: {err_body}"),
                    "retryable": retryable,
                    "retry_after_sec": round(retry_after, 2) if retry_after else 0.0,
                })
                if exc.code in (400, 404, 415):
                    if media_request:
                        raise MediaEmbeddingUnsupported(f"embedding request rejected: HTTP {exc.code}") from exc
                    break
                if not retryable or attempt == 5:
                    break
                wait = retry_after + 2.0 if retry_after > 0 else min(60.0, 2.0 ** (attempt + 2))
                time.sleep(min(75.0, wait))
            except MediaEmbeddingUnsupported:
                raise
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                self.budget.record_error({
                    "provider": "gemini-embedding", "model": EMBEDDING_MODEL, "tag": tag,
                    "attempt": attempt + 1, "error": sanitize_error(f"{type(exc).__name__}: {exc}"),
                    "retryable": True,
                })
                if attempt == 5:
                    break
                time.sleep(min(60.0, 2.0 ** (attempt + 2)))
        raise RuntimeError(f"Embedding request failed after retries: {type(last_exc).__name__}")

    def call_embedding(
        self,
        text: str,
        *,
        task_type: str = "RETRIEVAL_QUERY",
        tag: str = "",
        allow_cache: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """テキスト埋め込み（gemini-embedding-2）。"""
        if not self._gemini_key:
            raise RuntimeError("GEMINI_API_KEY is not configured")
        use_cache = self._allow_cache if allow_cache is None else allow_cache
        payload_repr = {"model": EMBEDDING_MODEL, "text": text, "task_type": task_type}
        key = self.cache.make_key("gemini-embedding", EMBEDDING_MODEL, payload_repr)
        if use_cache:
            hit = self.cache.get(key)
            if hit is not None:
                self.budget.note_cache_hit()
                out = dict(hit)
                out["cache_hit"] = True
                return out
        payload = {
            "model": f"models/{EMBEDDING_MODEL}",
            "content": {"parts": [{"text": text}]},
            "taskType": task_type,
        }
        return self._embedding_request(payload, tag=tag, cache_key=key, use_cache=use_cache, media_request=False)

    def call_embedding_media(
        self,
        part: ContentPart,
        *,
        task_type: str = "RETRIEVAL_DOCUMENT",
        tag: str = "",
        allow_cache: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """gemini-embedding-2 で画像/PDF を直接埋め込む（非対応時は MediaEmbeddingUnsupported）。"""
        if not self._gemini_key:
            raise RuntimeError("GEMINI_API_KEY is not configured")
        if part.kind not in ("image", "pdf"):
            raise ValueError(f"Unsupported media kind for embedding: {part.kind}")
        use_cache = self._allow_cache if allow_cache is None else allow_cache
        media_repr = parts_cache_repr([part])[0]
        payload_repr = {"model": EMBEDDING_MODEL, "media": media_repr, "task_type": task_type}
        key = self.cache.make_key("gemini-embedding-media", EMBEDDING_MODEL, payload_repr)
        if use_cache:
            hit = self.cache.get(key)
            if hit is not None:
                self.budget.note_cache_hit()
                out = dict(hit)
                out["cache_hit"] = True
                return out
        payload = {
            "model": f"models/{EMBEDDING_MODEL}",
            "content": {
                "parts": [{
                    "inline_data": {
                        "mime_type": part.mime_type or ("application/pdf" if part.kind == "pdf" else "image/png"),
                        "data": base64.b64encode(part.data or b"").decode("ascii"),
                    }
                }]
            },
            "taskType": task_type,
        }
        return self._embedding_request(payload, tag=tag, cache_key=key, use_cache=use_cache, media_request=True)

    def make_opencode_client(self, model: str = "gemini-decision-2", tag: str = "core-adapter") -> "OpenCodeDecisionClient":
        """PreRAGCurator / DecisionFiler / DecisionSorter へ渡せる DecisionClient アダプタを返す。"""
        return OpenCodeDecisionClient(self, model, tag=tag)


class OpenCodeDecisionClient:
    """Stage3Api.call_opencode を DecisionClient プロトコルへ適合させる薄いアダプタ。"""

    def __init__(self, api: Stage3Api, model: str = "gemini-decision-2", tag: str = "core-adapter") -> None:
        self._api = api
        self._model = model
        self.tag = tag
        self.call_count = 0

    @property
    def model(self) -> str:
        return self._model

    def health_check(self) -> bool:
        return True

    def decide(self, state: StateInput, questions: Dict[str, Dict[str, Any]]) -> SystemOneResponse:
        rec = self._api.call_opencode(self._model, state, questions, tag=self.tag)
        self.call_count += 1
        return SystemOneResponse(
            answers=rec.get("answers") or {},
            latency_ms=float(rec.get("latency_ms", 0.0) or 0.0),
            input_tokens=int(rec.get("input_tokens", 0) or 0),
            output_tokens=int(rec.get("output_tokens", 0) or 0),
        )


# ---------------------------------------------------------------------------
# OCR（ローカル完結・キャッシュ）
# ---------------------------------------------------------------------------

class LocalOcrService:
    """RapidOCR + PyMuPDF テキスト抽出のキャッシュ付きローカル OCR。"""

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
        try:
            self.cache_path.write_text(json.dumps(self._cache, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass

    def extract_file(self, path: Path, *, force: bool = False) -> Dict[str, Any]:
        """単一の PNG/PDF からテキストを抽出する（ファイル SHA-256 でキャッシュ）。"""
        p = Path(path)
        if not p.is_file():
            return {"text": "", "method": "missing", "engine_version": self.engine_version}
        digest = hash_data(p.read_bytes())
        if not force and digest in self._cache:
            return self._cache[digest]
        t0 = time.perf_counter()
        if p.suffix.lower() == ".pdf":
            import fitz
            doc = fitz.open(str(p))
            texts = [page.get_text() for page in doc]
            page_count = len(doc)
            doc.close()
            text = "\n".join(t.strip() for t in texts if t.strip())
            info = {
                "text": text,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "method": "pdf_text",
                "engine_version": "pymupdf",
                "page_count": page_count,
            }
        else:
            try:
                from PIL import Image
                import numpy as np
                img = Image.open(p).convert("RGB")
                res, _ = self._get_engine()(np.array(img))
                lines = [str(x[1]) for x in (res or []) if len(x) >= 2]
                info = {
                    "text": " | ".join(lines),
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                    "method": "rapidocr" if lines else "rapidocr_empty",
                    "engine_version": self.engine_version,
                }
            except Exception as exc:  # noqa: BLE001
                info = {
                    "text": "",
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                    "method": "rapidocr_error",
                    "engine_version": self.engine_version,
                    "error": sanitize_error(f"{type(exc).__name__}: {exc}"),
                }
        self._cache[digest] = info
        self._save_cache()
        return info

    def extract_text(self, path: Path) -> str:
        return str(self.extract_file(path).get("text", ""))


# ---------------------------------------------------------------------------
# 統計補助
# ---------------------------------------------------------------------------

def clopper_pearson( successes: int, trials: int, alpha: float = 0.05) -> List[float]:
    if trials <= 0:
        return [0.0, 0.0]
    lo, hi = clopper_pearson_ci(successes, trials, alpha)
    return [round(lo, 6), round(hi, 6)]


def paired_mcnemar(ok_a: Sequence[bool], ok_b: Sequence[bool]) -> Dict[str, Any]:
    res = mcnemar_exact_test(ok_a, ok_b)
    return {
        "a_only": int(res["a_only"]),
        "b_only": int(res["b_only"]),
        "n_discordant": int(res["n_discordant"]),
        "p_value": float(res["p_value"]),
    }


def paired_wilcoxon(a: Sequence[float], b: Sequence[float]) -> Dict[str, Any]:
    res = wilcoxon_signed_rank_test(a, b)
    return {k: round(float(v), 6) for k, v in res.items()}


def holm_bonferroni(p_values: Dict[str, float]) -> Dict[str, Dict[str, float]]:
    """Holm–Bonferroni 補正（入力: {name: p}）。"""
    items = sorted(p_values.items(), key=lambda kv: kv[1])
    m = len(items)
    out: Dict[str, Dict[str, float]] = {}
    running = 0.0
    for idx, (name, p) in enumerate(items):
        adj = min(1.0, max(running, float(p) * (m - idx)))
        running = adj
        out[name] = {"raw_p": float(p), "holm_adjusted_p": round(adj, 10)}
    return out


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(float(x) * float(y) for x, y in zip(a, b))
    na = math.sqrt(sum(float(x) * float(x) for x in a))
    nb = math.sqrt(sum(float(y) * float(y) for y in b))
    if na <= 1e-12 or nb <= 1e-12:
        return 0.0
    return dot / (na * nb)


def cosine_centroid(vectors: Sequence[Sequence[float]]) -> List[float]:
    if not vectors:
        return []
    dim = len(vectors[0])
    sums = [0.0] * dim
    for v in vectors:
        for i, x in enumerate(v):
            sums[i] += float(x)
    n = float(len(vectors))
    return [s / n for s in sums]


def load_api_keys(opencode_key_file: Optional[str] = None) -> Tuple[str, str]:
    """API キーを環境変数またはユーザー指定ファイルから読み込む（値は返すのみで出力しない）。"""
    load_dotenv(ROOT / ".env")
    opencode_key = os.getenv("OPENCODE_GO_API_KEY", "").strip()
    if not opencode_key and opencode_key_file:
        p = Path(opencode_key_file)
        if p.is_file():
            opencode_key = p.read_text(encoding="utf-8-sig").strip()
    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    return opencode_key, gemini_key


def latency_stats(values: Sequence[float]) -> Dict[str, Any]:
    """中央値・Q1/Q3・IQR・1.5 IQR 外れ値を返す。"""
    vals = sorted(float(v) for v in values)
    if not vals:
        return {"n": 0, "median_ms": None, "q1_ms": None, "q3_ms": None, "iqr_ms": None, "outlier_count": 0}
    n = len(vals)

    def quantile(q: float) -> float:
        if n == 1:
            return vals[0]
        pos = (n - 1) * q
        lo = int(math.floor(pos))
        hi = int(math.ceil(pos))
        if lo == hi:
            return vals[lo]
        return vals[lo] + (vals[hi] - vals[lo]) * (pos - lo)

    q1 = quantile(0.25)
    med = quantile(0.5)
    q3 = quantile(0.75)
    iqr = q3 - q1
    lo_f = q1 - 1.5 * iqr
    hi_f = q3 + 1.5 * iqr
    outliers = [v for v in vals if v < lo_f or v > hi_f]
    return {
        "n": n,
        "median_ms": round(med, 2),
        "q1_ms": round(q1, 2),
        "q3_ms": round(q3, 2),
        "iqr_ms": round(iqr, 2),
        "min_ms": round(vals[0], 2),
        "max_ms": round(vals[-1], 2),
        "outlier_count": len(outliers),
        "outliers_ms": [round(v, 2) for v in outliers[:10]],
    }


def extract_number(text: str) -> Optional[float]:
    """応答文字列から最初の数値を抽出する。"""
    m = re.search(r"-?\d+(?:[\.,]\d+)?", str(text).replace(",", ""))
    if not m:
        return None
    try:
        return float(m.group(0))
    except ValueError:
        return None
