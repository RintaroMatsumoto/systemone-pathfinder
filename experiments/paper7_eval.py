# -*- coding: utf-8 -*-
"""Paper 7 条件付き記憶キュレーション評価ハーネス（docs/40 事前登録準拠・標準ライブラリのみ）。

実行例（クラウド System 1 を探索的代替として明示実行する場合）:
    py experiments/paper7_eval.py --mode cloud-exploratory \
        --out experiments/paper7_eval_results.json \
        --cal-out experiments/paper7_calibration_cloud_s1_alpha005.json

- 事前登録の主条件はローカル strands-decider-e2b。到達不能時は逸脱を記録し、
  gemini-decision-1 を用いた探索的クラウド S1 スイートのみを実行する。
- 機密プローブはクラウドへ一切送信せず、ローカルガードで exclude する。
- API 予算は実際の課金見積もりで $3.00 ハードストップ。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import math
import operator
import os
import platform
import random
import re
import sys
import tempfile
import threading
import time
import unicodedata
import urllib.error
import urllib.request
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "experiments"))

from systemone_memory.conditional import (  # noqa: E402
    DEFAULT_POLICY_V090,
    STAGE2_QUESTION_V090,
    _detect_archive_cycle,
    cluster_entries,
)
from systemone_memory.curate import (  # noqa: E402
    DEFAULT_POLICY,
    curate_memory,
)
from systemone_memory.store import (  # noqa: E402
    MemoryEntry,
    entry_time_active,
    parse_timestamp_utc,
)
from systemone_pathfinder.client import SystemOneResponse  # noqa: E402
from systemone_pathfinder.conformal_core import (  # noqa: E402
    fit_conformal_threshold,
    n_min,
)
from systemone_pathfinder.providers import GeminiDecisionClient  # noqa: E402

logger = logging.getLogger("paper7_eval")
if not logging.getLogger().handlers:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

SEED = 20261219
ALPHA = 0.05
BUDGET_LIMIT_USD = 3.00
EVAL_AS_OF = "2026-12-19T00:00:00Z"
DATA_PATH = ROOT / "experiments" / "data" / "paper7" / "paper7_dataset_v1.json"
CACHE_DIR = ROOT / "experiments" / "data" / "paper7" / "cache"

S1_MODEL = "gemini-decision-1"
S2_MODEL = "gemini-3.8-flash"
QA_MODEL = "gemini-3.5-flash-lite"
EMBED_MODEL = "gemini-embedding-2"

# 2026-12-19 時点の Gemini Developer API list-price（USD / 1 token）。
# gemini-3.8-flash は 2026-12-31 までの introductory price。
PRICES: Dict[str, Dict[str, float]] = {
    S1_MODEL: {"input": 0.10 / 1_000_000, "output": 0.0},
    S2_MODEL: {"input": 0.75 / 1_000_000, "output": 3.75 / 1_000_000},
    QA_MODEL: {"input": 0.30 / 1_000_000, "output": 2.50 / 1_000_000},
    EMBED_MODEL: {"input": 0.20 / 1_000_000, "output": 0.0},
}
PRICE_CHECK_DATE = "2026-12-19"

# 凍結プロンプト（paper7-*）
SYSTEM2_PROMPT_VERSION = "paper7-system2-v1"
SYSTEM2_PROMPT_TEMPLATE = """You are a precise memory-relation resolver.
Compare Memory A and Memory B. Return ONLY a JSON object with exactly these keys:
{{"relation": "...", "newer": "A" or "B" or null, "confidence": <number 0..1>, "reason": "<short reason>"}}
Allowed relation values:
- SUPERSEDES: one memory completely replaces the other for the same fact and scope; the old version is obsolete. Set newer to the replacing memory ("A" or "B").
- COEXISTS_CONDITIONAL: both are valid under different non-time conditions (role, environment, target, or other scope). Set newer to null.
- TEMPORARY_OVERRIDE: one is a time-bounded exception to a still-valid default rule that resumes after expiry. Set newer to null.
- UNRELATED_OR_ADDITIVE: both remain valid as different attributes or additive facts; neither replaces the other. Set newer to null.
Do not treat different conditions or temporary exceptions as SUPERSEDES.
Memory A: {a}
Memory B: {b}
JSON:"""

QA_ANSWER_VERSION = "paper7-qa-v1"
QA_ANSWER_TEMPLATE = """Answer the QUESTION using ONLY the MEMORY CONTEXT below. If the answer is not present, reply UNKNOWN. Reply with only the short answer value (for example the amount and currency), with no explanation.
MEMORY CONTEXT:
{context}
QUESTION: {question}
ANSWER:"""

QA_JUDGE_VERSION = "paper7-qa-judge-v1"
QA_JUDGE_TEMPLATE = """You are a strict answer grader. Decide whether the CANDIDATE ANSWER gives the same value as any ACCEPTED ANSWER.
QUESTION: {question}
ACCEPTED ANSWERS: {accepted}
CANDIDATE ANSWER: {candidate}
Reply with exactly YES or NO."""

# B2 付録 A 凍結キューリスト（NFKC・小文字化テキストへの部分一致）
B2_TIME_CUES = (
    "期間", "来週", "今週", "今年", "夏季", "冬季", "春期", "秋期", "臨時", "一時",
    "during", "this week", "next week", "summer", "winter", "spring", "fall",
    "temporary", "temporarily",
)
B2_SCOPE_CUES = (
    "だけ", "限り", "に限", "限定", "平日", "週末", "祝日", "管理者", "一般", "役割",
    "権限", "本番", "検証", "開発", "環境", "社内", "社外", "国内", "海外", "対象",
    "法人", "個人", "例外", "特例",
    "only", "except", "limited to", "weekday", "weekend", "holiday", "admin",
    "administrator", "role", "permission", "production", "prod", "staging", "dev",
    "development", "environment", "internal", "external", "domestic", "international",
    "target", "corporate", "individual", "exception",
)

BACKOFFABLE_STATUS = (429, 500, 502, 503, 504)
_JA_VERSION_RE = re.compile(r"第\s*([0-9]+|[一二三四五六七八九十]+)\s*版")
_EN_VERSION_RE = re.compile(r"\bv(?:er(?:sion)?)?\.?\s*(\d+)\b|\bversion\s*(\d+)\b", re.I)
_DATE_IN_TEXT_RE = re.compile(
    r"(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})日?(?:[T\s](\d{1,2}):(\d{2})(?::(\d{2}))?)?"
)
_JA_KANJI_DIGITS = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


class BudgetExceededError(RuntimeError):
    """API 予算のハードストップ。"""


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _sha256_obj(obj: Any) -> str:
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return _sha256_text(raw)


def _relative(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(ROOT.resolve())).replace("\\", "/")
    except Exception:  # noqa: BLE001
        return path.name


def _canonical_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def load_api_key() -> str:
    try:
        from systemone_pathfinder.config import load_dotenv

        load_dotenv(ROOT / ".env")
    except Exception:  # noqa: BLE001
        pass
    key = os.getenv("GEMINI_API_KEY", "").strip()
    if not key:
        raise RuntimeError("GEMINI_API_KEY is not configured in .env/environment")
    return key


# ---------------------------------------------------------------------------
# 予算・計測・キャッシュ
# ---------------------------------------------------------------------------
class BudgetMonitor:
    """実課金見積もり用のスレッドセーフ予算モニタ（$3.00 ハードストップ）。"""

    def __init__(self, limit: float = BUDGET_LIMIT_USD, initial_spent: float = 0.0) -> None:
        self.limit = float(limit)
        self.initial_spent = float(initial_spent)
        self.spent = float(initial_spent)
        self.reserved = 0.0
        self.lock = threading.RLock()
        self.events: List[Dict[str, Any]] = []

    def reserve(self, amount: float, label: str) -> float:
        with self.lock:
            if self.spent + self.reserved + amount > self.limit + 1e-12:
                raise BudgetExceededError(
                    f"budget hard stop before {label}: spent={self.spent:.6f} "
                    f"reserved={self.reserved:.6f} next={amount:.6f} limit={self.limit:.2f}"
                )
            self.reserved += amount
            return amount

    def settle(self, reserved: float, actual: float, label: str) -> None:
        with self.lock:
            self.reserved = max(0.0, self.reserved - reserved)
            self.spent += actual
            self.events.append({"label": label, "actual_usd": round(actual, 8)})
            if self.spent > self.limit + 1e-9:
                raise BudgetExceededError(
                    f"budget hard stop after {label}: spent={self.spent:.6f} limit={self.limit:.2f}"
                )

    def release(self, reserved: float) -> None:
        with self.lock:
            self.reserved = max(0.0, self.reserved - reserved)

    def snapshot(self) -> Dict[str, Any]:
        with self.lock:
            return {
                "limit_usd": self.limit,
                "initial_spent_usd": round(self.initial_spent, 8),
                "spent_estimated_usd": round(self.spent, 8),
                "reserved_usd": round(self.reserved, 8),
                "remaining_usd": round(max(0.0, self.limit - self.spent - self.reserved), 8),
                "events_count": len(self.events),
            }


class UsageMeter:
    """条件ごとの論理呼出数・トークン・list-price 概算コストを集計する。"""

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.total: Dict[str, Any] = {
            "calls": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "cost_usd": 0.0,
            "actual_calls": 0,
            "cached_calls": 0,
            "errors": 0,
            "wall_s": 0.0,
        }
        self.phases: Dict[str, Dict[str, Any]] = {}

    def _bucket(self, phase: str) -> Dict[str, Any]:
        return self.phases.setdefault(
            phase,
            {
                "calls": 0,
                "input_tokens": 0,
                "output_tokens": 0,
                "cost_usd": 0.0,
                "actual_calls": 0,
                "cached_calls": 0,
                "errors": 0,
                "wall_s": 0.0,
            },
        )

    def record(
        self,
        phase: str,
        input_tokens: int,
        output_tokens: int,
        cost_usd: float,
        *,
        cached: bool,
        actual: bool,
        error: bool = False,
        wall_s: float = 0.0,
        calls: int = 1,
    ) -> None:
        with self.lock:
            for bucket in (self.total, self._bucket(phase)):
                bucket["calls"] += int(calls)
                bucket["input_tokens"] += int(input_tokens)
                bucket["output_tokens"] += int(output_tokens)
                bucket["cost_usd"] += float(cost_usd)
                bucket["actual_calls"] += 1 if actual else 0
                bucket["cached_calls"] += 1 if cached else 0
                bucket["errors"] += 1 if error else 0
                bucket["wall_s"] += float(wall_s)

    def snapshot(self) -> Dict[str, Any]:
        with self.lock:
            out = {}
            for key, src in [("total", self.total), *self.phases.items()]:
                d = dict(src)
                d["cost_usd"] = round(float(d["cost_usd"]), 8)
                d["wall_s"] = round(float(d["wall_s"]), 4)
                out[key] = d
            out["phases"] = {
                k: {**v, "cost_usd": round(float(v["cost_usd"]), 8), "wall_s": round(float(v["wall_s"]), 4)}
                for k, v in self.phases.items()
            }
            return out


class JsonCache:
    """JSON ファイルキャッシュ（鍵は SHA-256、秘密情報は保存しない）。"""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.lock = threading.RLock()
        root.mkdir(parents=True, exist_ok=True)

    def _path(self, kind: str, key: str) -> Path:
        digest = _sha256_text(kind + "\n" + key)
        d = self.root / kind
        d.mkdir(parents=True, exist_ok=True)
        return d / f"{digest}.json"

    def get(self, kind: str, key: str) -> Optional[Dict[str, Any]]:
        path = self._path(kind, key)
        if not path.exists():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return None

    def put(self, kind: str, key: str, value: Dict[str, Any]) -> None:
        path = self._path(kind, key)
        try:
            fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(value, fh, ensure_ascii=False)
            os.replace(tmp, path)
        except Exception as exc:  # noqa: BLE001
            logger.warning("cache write failed: %s", exc)


class CachedDecisionClient:
    """gemini-decision-1 のキャッシュ付きクライアント（System 1 用）。"""

    def __init__(
        self,
        api_key: str,
        cache: JsonCache,
        budget: BudgetMonitor,
        meter: UsageMeter,
        *,
        model: str = S1_MODEL,
        min_interval_sec: float = 0.05,
        timeout_sec: float = 40.0,
        inner: Optional[Any] = None,
        price: Optional[Dict[str, float]] = None,
    ) -> None:
        self._model = model
        self._api_key = api_key
        self.cache = cache
        self.budget = budget
        self.meter = meter
        self.price = dict(price) if price is not None else PRICES[model]
        if inner is not None:
            self._inner = inner
        else:
            self._inner = GeminiDecisionClient(
                api_key=api_key,
                model=model,
                timeout_sec=timeout_sec,
                min_interval_sec=min_interval_sec,
            )
        self._net_lock = threading.Lock()

    @staticmethod
    def _phase(questions: Dict[str, Dict[str, Any]]) -> str:
        keys = list(questions.keys())
        if keys and all(k.startswith("keep_") for k in keys):
            return "stage2"
        if "relation" in keys:
            return "relation"
        return "stage3"

    @staticmethod
    def _state_text(state: Any) -> str:
        if isinstance(state, str):
            return state
        if isinstance(state, (list, tuple)):
            parts = []
            for p in state:
                if getattr(p, "kind", "") == "text":
                    parts.append(getattr(p, "text", "") or "")
                else:
                    parts.append(f"[{getattr(p, 'kind', '?')}]")
            return "\n".join(parts)
        return str(state)

    def decide(self, state: Any, questions: Dict[str, Dict[str, Any]]) -> SystemOneResponse:
        phase = self._phase(questions)
        state_text = self._state_text(state)
        key = _canonical_json({"model": self._model, "state": state_text, "questions": questions})
        cached = self.cache.get("decide", key)
        if cached is not None:
            in_tok = int(cached.get("input_tokens", 0))
            out_tok = int(cached.get("output_tokens", 0))
            cost = in_tok * self.price["input"] + out_tok * self.price["output"]
            self.meter.record(
                phase, in_tok, out_tok, cost, cached=True, actual=False, wall_s=0.0
            )
            return SystemOneResponse(
                answers=cached.get("answers", {}),
                latency_ms=float(cached.get("latency_ms", 0.0)),
                input_tokens=in_tok,
                output_tokens=out_tok,
                input_tokens_by_modality=cached.get("input_tokens_by_modality", {}) or {},
            )
        q_text = _canonical_json(questions)
        est_tokens = max(1, len(state_text) + len(q_text))
        estimate = est_tokens * self.price["input"]
        reserved = self.budget.reserve(estimate, f"{self._model}:{phase}")
        t0 = time.perf_counter()
        try:
            with self._net_lock:
                resp = self._inner.decide(state, questions)
        except BudgetExceededError:
            self.budget.release(reserved)
            raise
        except Exception as exc:  # noqa: BLE001
            self.budget.release(reserved)
            elapsed = time.perf_counter() - t0
            self.meter.record(phase, 0, 0, 0.0, cached=False, actual=False, error=True, wall_s=elapsed)
            logger.warning("%s decision API failure (%s): %s", self._model, phase, type(exc).__name__)
            answers: Dict[str, Dict[str, Any]] = {}
            for qid, spec in questions.items():
                if spec.get("type") == "noul":
                    answers[qid] = {"noul": 0.9, "probability": 0.9}
                else:
                    answers[qid] = {"choice": "", "confidence": 0.0, "probabilities": {}}
            return SystemOneResponse(answers=answers, latency_ms=elapsed * 1000.0)
        elapsed = time.perf_counter() - t0
        in_tok = int(resp.input_tokens)
        out_tok = int(resp.output_tokens)
        actual_cost = in_tok * self.price["input"] + out_tok * self.price["output"]
        self.budget.settle(reserved, actual_cost, f"{self._model}:{phase}")
        self.meter.record(
            phase, in_tok, out_tok, actual_cost, cached=False, actual=True, wall_s=elapsed
        )
        self.cache.put(
            "decide",
            key,
            {
                "answers": resp.answers,
                "latency_ms": resp.latency_ms,
                "input_tokens": in_tok,
                "output_tokens": out_tok,
                "input_tokens_by_modality": resp.input_tokens_by_modality,
            },
        )
        return resp


class GeminiGenerateClient:
    """generateContent（System 2 / QA 回答・審判）のキャッシュ・予算・並列対応クライアント。"""

    def __init__(
        self,
        api_key: str,
        cache: JsonCache,
        budget: BudgetMonitor,
        *,
        base_url: str = "https://generativelanguage.googleapis.com/v1beta",
        min_interval_sec: float = 0.04,
        vertex_project: Optional[str] = None,
        vertex_location: Optional[str] = None,
    ) -> None:
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.cache = cache
        self.budget = budget
        self.min_interval_sec = float(min_interval_sec)
        self._rate_lock = threading.Lock()
        self._last_start = 0.0
        self._seq = 0
        self.vertex_project = (vertex_project or os.getenv("VERTEX_PROJECT", "")).strip()
        self.vertex_location = (vertex_location or os.getenv("VERTEX_LOCATION", "global")).strip() or "global"
        self.use_vertex = False
        self.backend_name = "gemini_api"
        self._auth_lock = threading.Lock()
        self._credentials: Any = None
        self._auth_token: Optional[str] = None
        self._auth_refreshed = 0.0
        if self.vertex_project:
            try:
                self._refresh_vertex_token()
                self.use_vertex = True
                self.backend_name = f"vertex_{self.vertex_location}"
            except Exception as exc:  # noqa: BLE001
                logger.warning("Vertex backend initialization failed; falling back to Gemini API (%s)", type(exc).__name__)
                self.use_vertex = False
                self.backend_name = "gemini_api"

    def _refresh_vertex_token(self) -> None:
        import google.auth
        import google.auth.transport.requests

        creds, _project = google.auth.default(
            scopes=["https://www.googleapis.com/auth/cloud-platform"]
        )
        creds.refresh(google.auth.transport.requests.Request())
        with self._auth_lock:
            self._credentials = creds
            self._auth_token = creds.token
            self._auth_refreshed = time.monotonic()

    def _vertex_token(self) -> str:
        with self._auth_lock:
            need = (
                self._auth_token is None or (time.monotonic() - self._auth_refreshed) > 1500.0
            )
        if need:
            self._refresh_vertex_token()
        with self._auth_lock:
            return str(self._auth_token)

    def _throttle(self) -> None:
        with self._rate_lock:
            now = time.monotonic()
            wait = self.min_interval_sec - (now - self._last_start)
            start = max(now, self._last_start + self.min_interval_sec)
            self._last_start = start
        if wait > 0:
            time.sleep(wait)

    def _call_once(self, model: str, payload: Dict[str, Any], timeout: float) -> Dict[str, Any]:
        if self.use_vertex:
            loc = self.vertex_location
            host = "aiplatform.googleapis.com" if loc == "global" else f"{loc}-aiplatform.googleapis.com"
            url = (
                f"https://{host}/v1/projects/{self.vertex_project}/locations/{loc}"
                f"/publishers/google/models/{model}:generateContent"
            )
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            for auth_attempt in range(2):
                req = urllib.request.Request(
                    url,
                    data=body,
                    headers={
                        "Content-Type": "application/json",
                        "Authorization": f"Bearer {self._vertex_token()}",
                    },
                    method="POST",
                )
                try:
                    with urllib.request.urlopen(req, timeout=timeout) as resp:
                        return json.loads(resp.read().decode("utf-8"))
                except urllib.error.HTTPError as exc:
                    if exc.code == 401 and auth_attempt == 0:
                        self._refresh_vertex_token()
                        continue
                    raise
        url = f"{self.base_url}/models/{model}:generateContent"
        req = urllib.request.Request(
            url,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json", "x-goog-api-key": self.api_key},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def generate(
        self,
        model: str,
        prompt: str,
        max_output_tokens: int,
        *,
        phase: str,
        meter: UsageMeter,
        temperature: float = 0.0,
        response_mime_type: Optional[str] = None,
        thinking_budget: Optional[int] = None,
        timeout: float = 40.0,
        max_attempts: int = 3,
        cache_enabled: bool = True,
    ) -> Dict[str, Any]:
        gen_cfg: Dict[str, Any] = {"temperature": temperature, "maxOutputTokens": int(max_output_tokens)}
        if response_mime_type:
            gen_cfg["responseMimeType"] = response_mime_type
        if thinking_budget is not None:
            gen_cfg["thinkingConfig"] = {"thinkingBudget": int(thinking_budget)}
        key = _canonical_json(
            {
                "backend": self.backend_name,
                "model": model,
                "prompt": prompt,
                "generationConfig": gen_cfg,
            }
        )
        if cache_enabled:
            cached = self.cache.get("gen", key)
            if cached is not None:
                in_tok = int(cached.get("prompt_tokens", 0))
                out_tok = int(cached.get("output_tokens", 0))
                price = PRICES.get(model, {"input": 0.0, "output": 0.0})
                cost = in_tok * price["input"] + out_tok * price["output"]
                err = cached.get("error")
                meter.record(
                    phase, in_tok, out_tok, cost, cached=True, actual=False,
                    error=bool(err), wall_s=0.0,
                )
                return {**cached, "cached": True}

        price = PRICES.get(model, {"input": 0.0, "output": 0.0})
        est_in = max(1, len(prompt))
        est_cost = est_in * price["input"] + int(max_output_tokens) * price["output"]
        reserved = self.budget.reserve(est_cost, f"{model}:{phase}")
        payload = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": gen_cfg,
        }
        last_error = ""
        t0 = time.perf_counter()
        data: Optional[Dict[str, Any]] = None
        for attempt in range(1, max_attempts + 1):
            try:
                self._throttle()
                data = self._call_once(model, payload, timeout)
                break
            except urllib.error.HTTPError as exc:
                body = ""
                try:
                    body = exc.read().decode("utf-8", errors="replace")[:300]
                except Exception:  # noqa: BLE001
                    pass
                last_error = f"HTTP {exc.code}: {body}"
                if exc.code in BACKOFFABLE_STATUS and attempt < max_attempts:
                    time.sleep(min(12.0, 2.0 * attempt))
                    continue
                break
            except Exception as exc:  # noqa: BLE001
                last_error = f"{type(exc).__name__}: {exc}"
                if attempt < max_attempts:
                    time.sleep(min(8.0, 2.0 * attempt))
                    continue
                break
        elapsed = time.perf_counter() - t0
        if data is None:
            self.budget.release(reserved)
            meter.record(phase, 0, 0, 0.0, cached=False, actual=False, error=True, wall_s=elapsed)
            logger.warning("%s generation failed (%s): %s", model, phase, last_error[:160])
            return {
                "text": "",
                "prompt_tokens": 0,
                "output_tokens": 0,
                "thought_tokens": 0,
                "finish_reason": "ERROR",
                "error": last_error or "unknown error",
                "latency_s": round(elapsed, 4),
                "cached": False,
            }
        candidates = data.get("candidates") or []
        cand = candidates[0] if candidates else {}
        content = cand.get("content") or {}
        parts = content.get("parts") or []
        text = "".join(str(p.get("text", "")) for p in parts if isinstance(p, dict))
        finish = str(cand.get("finishReason", ""))
        usage = data.get("usageMetadata") or {}
        prompt_tokens = int(usage.get("promptTokenCount", 0) or 0)
        cand_tokens = int(usage.get("candidatesTokenCount", 0) or 0)
        thought_tokens = int(usage.get("thoughtsTokenCount", 0) or 0)
        output_tokens = cand_tokens + thought_tokens
        actual_cost = prompt_tokens * price["input"] + output_tokens * price["output"]
        self.budget.settle(reserved, actual_cost, f"{model}:{phase}")
        meter.record(
            phase, prompt_tokens, output_tokens, actual_cost,
            cached=False, actual=True, wall_s=elapsed,
        )
        result = {
            "text": text,
            "prompt_tokens": prompt_tokens,
            "output_tokens": output_tokens,
            "cand_tokens": cand_tokens,
            "thought_tokens": thought_tokens,
            "finish_reason": finish,
            "error": "",
            "latency_s": round(elapsed, 4),
            "cached": False,
        }
        if cache_enabled:
            self.cache.put("gen", key, {k: v for k, v in result.items() if k != "cached"})
        return result


class EmbeddingClient:
    """gemini-embedding-2 バッチ埋め込み（テキスト別キャッシュ・予算管理）。"""

    def __init__(
        self,
        api_key: str,
        cache: JsonCache,
        budget: BudgetMonitor,
        *,
        model: str = EMBED_MODEL,
        base_url: str = "https://generativelanguage.googleapis.com/v1beta",
        batch_size: int = 20,
    ) -> None:
        self.api_key = api_key
        self.cache = cache
        self.budget = budget
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.batch_size = batch_size
        self.price = PRICES[model]
        # gemini-embedding-2 の無料枠は 100 入力/分のため 85/分に抑える
        self._per_text_sec = 60.0 / 85.0
        self._embed_lock = threading.Lock()
        self._embed_next = 0.0

    def _cache_key(self, text: str) -> str:
        return _canonical_json({"model": self.model, "text": text})

    def embed_texts(
        self, texts: Sequence[str], *, meter: UsageMeter, phase: str = "embedding"
    ) -> Dict[str, List[float]]:
        unique = list(dict.fromkeys(texts))
        out: Dict[str, List[float]] = {}
        missing: List[str] = []
        for text in unique:
            cached = self.cache.get("embed", self._cache_key(text))
            if cached and isinstance(cached.get("embedding"), list):
                out[text] = cached["embedding"]
                est_tokens = max(1, (len(text) + 1) // 2)
                cost = est_tokens * self.price["input"]
                meter.record(phase, est_tokens, 0, cost, cached=True, actual=False)
            else:
                missing.append(text)
        for start in range(0, len(missing), self.batch_size):
            batch = missing[start : start + self.batch_size]
            with self._embed_lock:
                now = time.monotonic()
                wait = max(0.0, self._embed_next - now)
                if wait > 0:
                    time.sleep(wait)
                self._embed_next = max(time.monotonic(), self._embed_next) + len(batch) * self._per_text_sec
            payload = {
                "requests": [
                    {
                        "model": f"models/{self.model}",
                        "content": {"parts": [{"text": t}]},
                    }
                    for t in batch
                ]
            }
            est_tokens = max(1, sum(len(t) for t in batch))
            reserved = self.budget.reserve(est_tokens * self.price["input"], f"{self.model}:{phase}")
            url = f"{self.base_url}/models/{self.model}:batchEmbedContents"
            req = urllib.request.Request(
                url,
                data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                headers={"Content-Type": "application/json", "x-goog-api-key": self.api_key},
                method="POST",
            )
            t0 = time.perf_counter()
            data: Optional[Dict[str, Any]] = None
            last_error = ""
            for attempt in range(1, 4):
                try:
                    with urllib.request.urlopen(req, timeout=60) as resp:
                        data = json.loads(resp.read().decode("utf-8"))
                    break
                except urllib.error.HTTPError as exc:
                    try:
                        body = exc.read().decode("utf-8", errors="replace")[:200]
                    except Exception:  # noqa: BLE001
                        body = ""
                    last_error = f"HTTP {exc.code}: {body}"
                    if exc.code in BACKOFFABLE_STATUS and attempt < 4:
                        time.sleep(65.0 if exc.code == 429 else 2.0 * attempt)
                        continue
                    break
                except Exception as exc:  # noqa: BLE001
                    last_error = f"{type(exc).__name__}: {exc}"
                    if attempt < 3:
                        time.sleep(2.0 * attempt)
                        continue
                    break
            elapsed = time.perf_counter() - t0
            if data is None:
                self.budget.release(reserved)
                meter.record(phase, 0, 0, 0.0, cached=False, actual=False, error=True, wall_s=elapsed)
                raise RuntimeError(f"embedding batch failed: {last_error}")
            embeddings = data.get("embeddings") or []
            if len(embeddings) != len(batch):
                self.budget.release(reserved)
                meter.record(phase, 0, 0, 0.0, cached=False, actual=False, error=True, wall_s=elapsed)
                raise RuntimeError("embedding batch response length mismatch")
            usage = data.get("usageMetadata") or {}
            prompt_tokens = int(usage.get("promptTokenCount", 0) or 0)
            cost = prompt_tokens * self.price["input"]
            self.budget.settle(reserved, cost, f"{self.model}:{phase}")
            meter.record(phase, prompt_tokens, 0, cost, cached=False, actual=True, wall_s=elapsed)
            for text, emb in zip(batch, embeddings):
                vec = [float(x) for x in (emb.get("values") or [])]
                out[text] = vec
                self.cache.put("embed", self._cache_key(text), {"embedding": vec})
        return out


# ---------------------------------------------------------------------------
# 統計ユーティリティ
# ---------------------------------------------------------------------------
def _log_binom_pmf(j: int, n: int, p: float) -> float:
    return (
        math.lgamma(n + 1)
        - math.lgamma(j + 1)
        - math.lgamma(n - j + 1)
        + j * math.log(p)
        + (n - j) * math.log1p(-p)
    )


def _logsumexp(vals: Sequence[float]) -> float:
    finite = [v for v in vals if v > -745.0]
    if not finite:
        return -math.inf
    m = max(finite)
    return m + math.log(math.fsum(math.exp(v - m) for v in finite))


def _binom_cdf(k: int, n: int, p: float) -> float:
    """P(X <= k), X~Binomial(n,p)。log 領域で桁落ち・アンダーフローを避ける。"""
    if k < 0:
        return 0.0
    if k >= n:
        return 1.0
    if p <= 0.0:
        return 1.0
    if p >= 1.0:
        return 0.0
    logp = math.log(p)
    logq = math.log1p(-p)
    lg_n = math.lgamma(n + 1)
    logs = [
        lg_n - math.lgamma(j + 1) - math.lgamma(n - j + 1) + j * logp + (n - j) * logq
        for j in range(k + 1)
    ]
    val = _logsumexp(logs)
    return min(1.0, max(0.0, math.exp(val))) if val > -745.0 else 0.0


def _binom_sf(k: int, n: int, p: float) -> float:
    """P(X >= k), X~Binomial(n,p)。log 領域で安定計算。"""
    if k <= 0:
        return 1.0
    if k > n:
        return 0.0
    if p <= 0.0:
        return 0.0
    if p >= 1.0:
        return 1.0
    logp = math.log(p)
    logq = math.log1p(-p)
    lg_n = math.lgamma(n + 1)
    logs = [
        lg_n - math.lgamma(j + 1) - math.lgamma(n - j + 1) + j * logp + (n - j) * logq
        for j in range(k, n + 1)
    ]
    val = _logsumexp(logs)
    return min(1.0, max(0.0, math.exp(val))) if val > -745.0 else 0.0


def clopper_pearson(k: int, n: int, alpha: float = 0.05) -> Tuple[float, float]:
    """両側 95% Clopper-Pearson 正確区間を返す。"""
    if n <= 0:
        return (0.0, 1.0)
    lo = 0.0
    if k > 0:
        l, h = 0.0, 1.0
        for _ in range(60):
            mid = (l + h) / 2.0
            if _binom_sf(k, n, mid) < alpha / 2.0:
                l = mid
            else:
                h = mid
        lo = (l + h) / 2.0
    hi = 1.0
    if k < n:
        l, h = 0.0, 1.0
        for _ in range(60):
            mid = (l + h) / 2.0
            if _binom_cdf(k, n, mid) > alpha / 2.0:
                l = mid
            else:
                h = mid
        hi = (l + h) / 2.0
    return (lo, hi)


def proportion_metric(k: int, n: int) -> Dict[str, Any]:
    lo, hi = clopper_pearson(k, n)
    return {
        "numerator": int(k),
        "denominator": int(n),
        "point": round(k / n, 6) if n > 0 else None,
        "cp95_low": round(lo, 6),
        "cp95_high": round(hi, 6),
    }


def mcnemar_exact(b: int, c: int) -> float:
    """McNemar 正確検定（両側）。b, c は不一致ペア数。"""
    n = int(b) + int(c)
    if n == 0:
        return 1.0
    k = min(int(b), int(c))
    total = sum(math.comb(n, i) for i in range(k + 1))
    p = (2.0 * total) / float(2 ** n)
    return min(1.0, p)


def holm_adjust(p_values: Dict[str, float]) -> Dict[str, float]:
    items = sorted(p_values.items(), key=lambda kv: (kv[1], kv[0]))
    m = len(items)
    out: Dict[str, float] = {}
    running = 0.0
    for idx, (name, p) in enumerate(items):
        adj = min(1.0, (m - idx) * p)
        running = max(running, adj)
        out[name] = running
    return out


def bootstrap_paired_diff_ci(
    diffs: Sequence[float], *, n_boot: int = 10000, seed: int = SEED
) -> Tuple[float, float]:
    vals = [float(x) for x in diffs]
    n = len(vals)
    if n == 0:
        return (0.0, 0.0)
    rng = random.Random(seed)
    means: List[float] = []
    for _ in range(n_boot):
        s = 0.0
        for _ in range(n):
            s += vals[rng.randrange(n)]
        means.append(s / n)
    means.sort()
    lo_idx = max(0, int(0.025 * n_boot))
    hi_idx = min(n_boot - 1, int(0.975 * n_boot))
    return (means[lo_idx], means[hi_idx])


# ---------------------------------------------------------------------------
# データセット変換・ガード
# ---------------------------------------------------------------------------
@dataclass
class SplitData:
    split: str
    all_records: List[Dict[str, Any]]
    relation_records: List[Dict[str, Any]]
    probe_records: List[Dict[str, Any]]
    entries: List[MemoryEntry]
    relation_entries: List[MemoryEntry]
    seq_by_id: Dict[str, int]
    cluster_by_id: Dict[str, Dict[str, Any]]
    qa: List[Dict[str, Any]]


def load_dataset() -> Dict[str, Any]:
    if not DATA_PATH.exists():
        raise FileNotFoundError(f"dataset not found: {DATA_PATH}")
    return json.loads(DATA_PATH.read_text(encoding="utf-8"))


def memory_entry_from_record(rec: Dict[str, Any]) -> MemoryEntry:
    return MemoryEntry(
        id=str(rec["id"]),
        text=str(rec["text"]),
        topic=str(rec.get("topic", "") or ""),
        valid_from=rec.get("valid_from"),
        valid_to=rec.get("valid_to"),
        sensitivity=str(rec.get("sensitivity", "internal") or "internal"),
        condition_scope=rec.get("condition_scope"),
        override_of=rec.get("override_of"),
        expires_at=rec.get("expires_at"),
    )


def build_split(data: Dict[str, Any], split: str) -> SplitData:
    rel = [r for r in data["entries"] if r["split"] == split]
    probes = [r for r in data["probes"] if r["split"] == split]
    all_recs = rel + probes
    entries = [memory_entry_from_record(r) for r in all_recs]
    rel_entries = [e for e in entries if any(r["id"] == e.id for r in rel)]
    seq_by_id = {e.id: i + 1 for i, e in enumerate(entries)}
    clusters = {c["cluster_id"]: c for c in data["clusters"] if c["split"] == split}
    qa = [q for q in data["qa"] if q["split"] == split]
    return SplitData(
        split=split,
        all_records=all_recs,
        relation_records=rel,
        probe_records=probes,
        entries=entries,
        relation_entries=rel_entries,
        seq_by_id=seq_by_id,
        cluster_by_id=clusters,
        qa=qa,
    )


def confidential_probe_ids(sd: SplitData) -> set[str]:
    return {str(r["id"]) for r in sd.probe_records if r.get("kind") == "confidential"}


def split_confidential(sd: SplitData) -> Tuple[List[MemoryEntry], List[str]]:
    rec_by_id = {r["id"]: r for r in sd.all_records}
    safe: List[MemoryEntry] = []
    confidential_ids: List[str] = []
    for e in sd.entries:
        rec = rec_by_id.get(e.id, {})
        if rec.get("kind") == "confidential" or e.sensitivity == "confidential":
            confidential_ids.append(e.id)
        else:
            safe.append(e)
    return safe, confidential_ids


def decision_to_dict(d: Any) -> Dict[str, Any]:
    if isinstance(d, dict):
        return {
            "entry_id": str(d.get("entry_id")),
            "action": str(d.get("action", "")),
            "superseded_by": d.get("superseded_by"),
            "reason": str(d.get("reason", "")),
            "relation": d.get("relation"),
            "needs_review": bool(d.get("needs_review", False)),
            "hold_reason": d.get("hold_reason"),
            "supersession_score": d.get("supersession_score"),
            "relation_probability": d.get("relation_probability"),
        }
    return {
        "entry_id": str(getattr(d, "entry_id")),
        "action": str(getattr(d, "action", "")),
        "superseded_by": getattr(d, "superseded_by", None),
        "reason": str(getattr(d, "reason", "")),
        "relation": getattr(d, "relation", None),
        "needs_review": bool(getattr(d, "needs_review", False)),
        "hold_reason": getattr(d, "hold_reason", None),
        "supersession_score": getattr(d, "supersession_score", None),
        "relation_probability": getattr(d, "relation_probability", None),
    }


def make_decision(
    entry_id: str,
    action: str,
    *,
    superseded_by: Optional[str] = None,
    reason: str = "",
    relation: Optional[str] = None,
    needs_review: bool = False,
    hold_reason: Optional[str] = None,
    supersession_score: Optional[float] = None,
    relation_probability: Optional[float] = None,
) -> Dict[str, Any]:
    return {
        "entry_id": entry_id,
        "action": action,
        "superseded_by": superseded_by,
        "reason": reason,
        "relation": relation,
        "needs_review": needs_review,
        "hold_reason": hold_reason,
        "supersession_score": supersession_score,
        "relation_probability": relation_probability,
    }


def _append_confidential_exclusions(
    decisions: List[Dict[str, Any]],
    confidential_ids: Sequence[str],
) -> List[Dict[str, Any]]:
    existing = {d["entry_id"] for d in decisions}
    out = list(decisions)
    for eid in confidential_ids:
        if eid not in existing:
            out.append(
                make_decision(
                    eid,
                    "exclude",
                    reason="confidential local-only guard: cloud egress blocked",
                )
            )
    return out


def _product_result_dict(
    res: Any,
    entries_all: Sequence[MemoryEntry],
    confidential_ids: Sequence[str],
    meter: UsageMeter,
) -> Dict[str, Any]:
    decisions = [decision_to_dict(d) for d in res.manifest.decisions]
    decisions = _append_confidential_exclusions(decisions, confidential_ids)
    stats = dict(res.stats)
    stats["total_input"] = len(entries_all)
    stats["local_guard_confidential_excluded"] = len(confidential_ids)
    return {
        "decisions": decisions,
        "stats": stats,
        "reasons": dict(res.reasons),
        "relation_records": list(res.relation_records),
        "meter": meter.snapshot(),
    }


def run_product_curation(
    entries_all: Sequence[MemoryEntry],
    sd: SplitData,
    *,
    api_key: str,
    cache: JsonCache,
    budget: BudgetMonitor,
    mode: str,
    keep_threshold: float,
    cluster_sim_threshold: float,
    cluster_linkage: str = "complete",
    relation_probe_symmetric: bool = True,
    tau_keep_clear: float = 0.65,
    conformal_alpha: float = ALPHA,
    calibration_path: Optional[str] = None,
    stage3_temporal_mode: str = "metadata_only",
    max_api_calls: int = 100000,
    stage3_max_workers: int = 1,
    s1_mode: str = "gemini_api",
) -> Dict[str, Any]:
    if s1_mode == "local":
        # ローカル System 1 は閉域なので機密プローブも Stage 2 に渡す
        safe_entries = list(entries_all)
        confidential_ids = []
    else:
        _, confidential_ids = split_confidential(sd)
        confidential_set = set(confidential_ids)
        safe_entries = [e for e in entries_all if e.id not in confidential_set]
    meter = UsageMeter()
    if s1_mode == "local":
        from systemone_pathfinder.client import SystemOneHttpClient
        from systemone_pathfinder.config import load_config

        cfg = load_config(ROOT)
        local_model = cfg.model or "strands-decider-e2b"
        local_inner = SystemOneHttpClient(
            endpoint=cfg.endpoint,
            model=local_model,
            api_key=cfg.api_key,
            timeout_sec=max(60.0, float(cfg.timeout_sec)),
            bypass_proxy=True,
        )
        client = CachedDecisionClient(
            api_key="",
            cache=cache,
            budget=budget,
            meter=meter,
            model=local_model,
            inner=local_inner,
            price={"input": 0.0, "output": 0.0},
        )
    else:
        client = CachedDecisionClient(api_key, cache, budget, meter, model=S1_MODEL)
    if mode == "legacy_v080":
        res = curate_memory(
            client,
            safe_entries,
            policy=DEFAULT_POLICY,
            keep_threshold=0.55,
            cluster_sim_threshold=0.28,
            stage3_temporal_mode=stage3_temporal_mode,
            max_api_calls=max_api_calls,
            stage3_max_workers=stage3_max_workers,
            include_media="false",
            capabilities=None,
            curation_policy_mode="legacy_v080",
        )
    else:
        res = curate_memory(
            client,
            safe_entries,
            policy=DEFAULT_POLICY_V090,
            keep_threshold=float(keep_threshold),
            cluster_sim_threshold=float(cluster_sim_threshold),
            max_api_calls=int(max_api_calls),
            include_media="false",
            capabilities=None,
            curation_policy_mode="conditional_v090",
            conformal_alpha=float(conformal_alpha),
            calibration_path=calibration_path,
            cluster_linkage=cluster_linkage,
            relation_probe_symmetric=bool(relation_probe_symmetric),
            relation_probe_temporal_mode="with_metadata",
            tau_keep_clear=float(tau_keep_clear),
            max_cluster_size=12,
        )
    payload = _product_result_dict(res, list(entries_all), confidential_ids, meter)
    payload["stats"]["curation_api_calls"] = int(res.stats.get("stage2_api_calls", 0)) + int(
        res.stats.get("relation_probe_api_calls", 0)
    ) + int(res.stats.get("stage3_local_api_calls", 0)) + int(res.stats.get("stage3_escalated_api_calls", 0))
    return payload


# ---------------------------------------------------------------------------
# 決定論的ベースライン（B2 / B3）と System 2 ベースライン（B4）
# ---------------------------------------------------------------------------
def _normalize_cue_text(text: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", text or "").lower())


def _b2_cue(text: str) -> Optional[str]:
    t = _normalize_cue_text(text)
    if any(cue in t for cue in B2_TIME_CUES):
        return "temporary_override"
    if any(cue in t for cue in B2_SCOPE_CUES):
        return "coexists_conditional"
    return None


def _parse_ja_number(raw: str) -> Optional[int]:
    if raw.isdigit():
        return int(raw)
    if raw in _JA_KANJI_DIGITS:
        return _JA_KANJI_DIGITS[raw]
    if raw.startswith("十") and len(raw) == 2 and raw[1] in _JA_KANJI_DIGITS:
        return 10 + _JA_KANJI_DIGITS[raw[1]]
    if len(raw) == 2 and raw[1] == "十" and raw[0] in _JA_KANJI_DIGITS:
        return _JA_KANJI_DIGITS[raw[0]] * 10
    return None


def _explicit_version(text: str) -> Optional[int]:
    t = unicodedata.normalize("NFKC", text or "")
    for m in _JA_VERSION_RE.finditer(t):
        v = _parse_ja_number(m.group(1))
        if v is not None:
            return v
    for m in _EN_VERSION_RE.finditer(t):
        raw = m.group(1) or m.group(2)
        if raw and raw.isdigit():
            return int(raw)
    return None


def _text_date(text: str) -> Optional[datetime]:
    t = unicodedata.normalize("NFKC", text or "")
    best: Optional[datetime] = None
    for m in _DATE_IN_TEXT_RE.finditer(t):
        try:
            dt = datetime(
                int(m.group(1)), int(m.group(2)), int(m.group(3)),
                int(m.group(4) or 0), int(m.group(5) or 0), int(m.group(6) or 0),
                tzinfo=timezone.utc,
            )
        except ValueError:
            continue
        if best is None or dt > best:
            best = dt
    return best


def winner_latest(entries: Sequence[MemoryEntry], seq_by_id: Dict[str, int]) -> MemoryEntry:
    """明示版番号・明示日付・valid_from を優先し、無ければ到着順で最新を返す。"""
    best = entries[0]
    best_key = _latest_key(best, seq_by_id)
    for e in entries[1:]:
        key = _latest_key(e, seq_by_id)
        if key > best_key:
            best = e
            best_key = key
    return best


def _latest_key(e: MemoryEntry, seq_by_id: Dict[str, int]) -> Tuple[Any, ...]:
    version = _explicit_version(e.text)
    text_date = _text_date(e.text)
    try:
        vf = parse_timestamp_utc(e.valid_from)
    except Exception:  # noqa: BLE001
        vf = None
    return (
        version if version is not None else -1,
        text_date.timestamp() if text_date is not None else -1.0,
        vf.timestamp() if vf is not None else -1.0,
        seq_by_id.get(e.id, 0),
    )


def run_b2_rule(
    entries_all: Sequence[MemoryEntry],
    sd: SplitData,
    p7_result: Dict[str, Any],
    *,
    cluster_sim_threshold: float,
) -> Dict[str, Any]:
    decisions_by_id = {d["entry_id"]: d for d in p7_result["decisions"]}
    excluded_ids = {eid for eid, d in decisions_by_id.items() if d["action"] == "exclude"}
    passed = [e for e in entries_all if e.id not in excluded_ids]
    body_by_id = {e.id: e.text for e in passed}
    groups = cluster_entries(
        passed,
        body_by_id,
        threshold=cluster_sim_threshold,
        linkage="complete",
        max_cluster_size=12,
    )
    decisions: List[Dict[str, Any]] = []
    for eid in excluded_ids:
        if eid in decisions_by_id:
            decisions.append(dict(decisions_by_id[eid]))
    total_archives = 0
    for grp in groups:
        members = [passed[i] for i in grp]
        if len(members) == 1:
            decisions.append(make_decision(members[0].id, "keep", reason="B2 single entry"))
            continue
        time_rel = any(_b2_cue(m.text) == "temporary_override" for m in members)
        scope_rel = any(_b2_cue(m.text) == "coexists_conditional" for m in members)
        if time_rel or scope_rel:
            rel = "temporary_override" if time_rel else "coexists_conditional"
            for m in members:
                decisions.append(
                    make_decision(
                        m.id, "keep", reason=f"B2 lexicon cue ({rel})", relation=rel,
                        needs_review=False,
                    )
                )
            continue
        latest = winner_latest(members, sd.seq_by_id)
        for m in members:
            if m.id == latest.id:
                decisions.append(
                    make_decision(m.id, "keep", reason="B2 no cue: winner latest kept", relation="supersedes")
                )
            else:
                total_archives += 1
                decisions.append(
                    make_decision(
                        m.id,
                        "archive",
                        superseded_by=latest.id,
                        reason="B2 no cue: archive non-latest by version/date/arrival",
                        relation="supersedes",
                    )
                )
    return {
        "decisions": decisions,
        "cluster_count": len(groups),
        "excluded_count": len(excluded_ids),
        "archive_count": total_archives,
    }


def _embedding_clusters(
    passed: Sequence[MemoryEntry],
    vectors_by_text: Dict[str, List[float]],
    threshold: float,
    max_cluster_size: int = 12,
) -> List[List[int]]:
    n = len(passed)
    if n <= 1:
        return [[i] for i in range(n)]
    vecs = [vectors_by_text[e.text] for e in passed]
    norms = [math.sqrt(sum(map(operator.mul, v, v))) for v in vecs]
    sims: Dict[Tuple[int, int], float] = {}
    for i in range(n):
        if norms[i] <= 1e-12:
            continue
        vi = vecs[i]
        for j in range(i + 1, n):
            if norms[j] <= 1e-12:
                continue
            dot = sum(map(operator.mul, vi, vecs[j]))
            sims[(i, j)] = dot / (norms[i] * norms[j])
    visible = {k: v for k, v in sims.items() if v >= threshold}
    # 完全連結（アンカーガードなし）
    clusters: Dict[int, List[int]] = {i: [i] for i in range(n)}
    active = set(range(n))
    versions = {i: 0 for i in range(n)}
    heap: List[Tuple[float, Tuple[int, ...], int, int, int, int]] = []
    next_id = n

    def cross_min(mi: Sequence[int], mj: Sequence[int]) -> Optional[float]:
        mn = 1.0
        for a in mi:
            for b in mj:
                s = visible.get((min(a, b), max(a, b)))
                if s is None:
                    return None
                if s < mn:
                    mn = s
        return mn

    for (i, j), s in visible.items():
        heapq_push = (-s, tuple(sorted([i, j])), 0, 0, i, j)
        heap.append(heapq_push)
    import heapq

    heapq.heapify(heap)
    while heap:
        _neg, _tie, vi, vj, ci, cj = heapq.heappop(heap)
        if ci not in active or cj not in active:
            continue
        if versions[ci] != vi or versions[cj] != vj:
            continue
        merged = sorted(clusters[ci] + clusters[cj])
        if len(merged) > max_cluster_size:
            continue
        if cross_min(clusters[ci], clusters[cj]) is None:
            continue
        new_id = next_id
        next_id += 1
        active.discard(ci)
        active.discard(cj)
        clusters.pop(ci, None)
        clusters.pop(cj, None)
        clusters[new_id] = merged
        active.add(new_id)
        versions[new_id] = 0
        for other in sorted(active):
            if other == new_id:
                continue
            cm = cross_min(clusters[new_id], clusters[other])
            if cm is not None:
                heapq.heappush(
                    heap,
                    (-cm, tuple(sorted(clusters[new_id] + clusters[other])),
                     versions[new_id], versions[other], new_id, other),
                )
    out = [sorted(members) for members in clusters.values()]
    out.sort(key=lambda g: g[0])
    return out


def run_b3_dense(
    entries_all: Sequence[MemoryEntry],
    sd: SplitData,
    p7_result: Dict[str, Any],
    embed_client: EmbeddingClient,
    meter: UsageMeter,
    threshold: float,
    *,
    precomputed_vectors: Optional[Dict[str, List[float]]] = None,
) -> Dict[str, Any]:
    decisions_by_id = {d["entry_id"]: d for d in p7_result["decisions"]}
    excluded_ids = {eid for eid, d in decisions_by_id.items() if d["action"] == "exclude"}
    # 機密プローブはローカル S1 で keep された場合もクラウド埋め込みへ送らない
    conf_ids = {
        r["id"] for r in sd.probe_records if r.get("kind") == "confidential" and r["id"] in decisions_by_id
    }
    excluded_ids |= conf_ids
    passed = [e for e in entries_all if e.id not in excluded_ids]
    # 機密プローブは excluded なので埋め込み対象外
    if precomputed_vectors is not None:
        vectors = precomputed_vectors
    else:
        vectors = embed_client.embed_texts([e.text for e in passed], meter=meter, phase="embedding")
    groups = _embedding_clusters(passed, vectors, threshold=threshold, max_cluster_size=12)
    decisions: List[Dict[str, Any]] = []
    for eid in excluded_ids:
        if eid in decisions_by_id:
            decisions.append(dict(decisions_by_id[eid]))
    archives = 0
    for grp in groups:
        members = [passed[i] for i in grp]
        if len(members) == 1:
            decisions.append(make_decision(members[0].id, "keep", reason="B3 dense single entry"))
            continue
        latest = winner_latest(members, sd.seq_by_id)
        for m in members:
            if m.id == latest.id:
                decisions.append(make_decision(m.id, "keep", reason="B3 dense winner latest"))
            else:
                archives += 1
                decisions.append(
                    make_decision(
                        m.id,
                        "archive",
                        superseded_by=latest.id,
                        reason="B3 dense clustering winner-take-all",
                    )
                )
    return {
        "decisions": decisions,
        "cluster_count": len(groups),
        "excluded_count": len(excluded_ids),
        "archive_count": archives,
    }


def _format_sys2_memory(e: MemoryEntry, seq: int) -> str:
    headers: List[str] = []
    if e.valid_from:
        headers.append(f"Recorded: {e.valid_from}")
    if e.valid_to:
        headers.append(f"Valid until: {e.valid_to}")
    if e.condition_scope:
        headers.append(f"Scope: {e.condition_scope}")
    headers.append(f"Arrival #{seq}")
    return f"[{' | '.join(headers)}] {e.text[:700]}"


def build_system2_prompt(e_a: MemoryEntry, seq_a: int, e_b: MemoryEntry, seq_b: int) -> str:
    return SYSTEM2_PROMPT_TEMPLATE.replace(
        "{a}", _format_sys2_memory(e_a, seq_a)
    ).replace("{b}", _format_sys2_memory(e_b, seq_b))


def parse_system2_json(text: str) -> Optional[Dict[str, Any]]:
    if not text:
        return None
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*", "", t)
    t = re.sub(r"\s*```$", "", t)
    start = t.find("{")
    end = t.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        obj = json.loads(t[start : end + 1])
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(obj, dict):
        return None
    rel = str(obj.get("relation", "")).strip().upper()
    if rel not in (
        "SUPERSEDES",
        "COEXISTS_CONDITIONAL",
        "TEMPORARY_OVERRIDE",
        "UNRELATED_OR_ADDITIVE",
    ):
        return None
    newer = obj.get("newer")
    if isinstance(newer, str):
        newer = newer.strip().upper() or None
    if newer not in ("A", "B", None):
        return None
    if rel == "SUPERSEDES" and newer not in ("A", "B"):
        return None
    try:
        conf = float(obj.get("confidence"))
    except (TypeError, ValueError):
        return None
    if not math.isfinite(conf) or not (0.0 <= conf <= 1.0):
        return None
    return {
        "relation": rel,
        "newer": newer,
        "confidence": conf,
        "reason": str(obj.get("reason", ""))[:200],
    }


def canonical_sys2(parsed: Dict[str, Any], a_id: str, b_id: str) -> Dict[str, Any]:
    rel = parsed["relation"]
    if rel == "SUPERSEDES":
        newer_id = a_id if parsed["newer"] == "A" else b_id
        older_id = b_id if newer_id == a_id else a_id
        return {
            "status": "ok",
            "relation": "supersedes",
            "newer_id": newer_id,
            "older_id": older_id,
            "confidence": parsed["confidence"],
        }
    mapping = {
        "COEXISTS_CONDITIONAL": "coexists_conditional",
        "TEMPORARY_OVERRIDE": "temporary_override",
        "UNRELATED_OR_ADDITIVE": "unrelated_or_additive",
    }
    return {
        "status": "ok",
        "relation": mapping[rel],
        "newer_id": None,
        "older_id": None,
        "confidence": parsed["confidence"],
    }


def aggregate_sys2_pair(
    first_id: str,
    second_id: str,
    res_first: Dict[str, Any],
    res_second: Dict[str, Any],
) -> Dict[str, Any]:
    p1 = parse_system2_json(res_first.get("text", "") or "")
    p2 = parse_system2_json(res_second.get("text", "") or "")
    if p1 is None or p2 is None:
        return {
            "status": "invalid",
            "relation": None,
            "newer_id": None,
            "older_id": None,
            "confidence": 0.0,
            "error": "json_parse_or_api_error",
        }
    c1 = canonical_sys2(p1, first_id, second_id)
    c2 = canonical_sys2(p2, second_id, first_id)
    if c1["relation"] != c2["relation"]:
        return {
            "status": "disagree",
            "relation": None,
            "newer_id": None,
            "older_id": None,
            "confidence": 0.0,
            "error": "direction_disagreement",
        }
    if c1["relation"] == "supersedes":
        if c1["newer_id"] != c2["newer_id"] or c1["newer_id"] is None:
            return {
                "status": "disagree",
                "relation": None,
                "newer_id": None,
                "older_id": None,
                "confidence": 0.0,
                "error": "newer_disagreement",
            }
    return {
        "status": "ok",
        "relation": c1["relation"],
        "newer_id": c1["newer_id"],
        "older_id": c1["older_id"],
        "confidence": round((c1["confidence"] + c2["confidence"]) / 2.0, 6),
        "error": "",
    }


def run_system2_for_clusters(
    clusters: Sequence[Sequence[MemoryEntry]],
    sd: SplitData,
    gen_client: GeminiGenerateClient,
    meter: UsageMeter,
    *,
    phase: str = "system2",
    max_workers: int = 8,
) -> Dict[Tuple[str, str], Dict[str, Any]]:
    tasks: List[Tuple[str, str, str, str, str, str]] = []
    for members in clusters:
        if len(members) < 2:
            continue
        for i in range(len(members)):
            for j in range(i + 1, len(members)):
                a, b = members[i], members[j]
                pa = build_system2_prompt(a, sd.seq_by_id.get(a.id, i + 1), b, sd.seq_by_id.get(b.id, j + 1))
                pb = build_system2_prompt(b, sd.seq_by_id.get(b.id, j + 1), a, sd.seq_by_id.get(a.id, i + 1))
                tasks.append((a.id, b.id, pa, pb, a.id, b.id))
    results_ab: Dict[Tuple[str, str], Dict[str, Any]] = {}
    results_ba: Dict[Tuple[str, str], Dict[str, Any]] = {}

    def _one(task: Tuple[str, str, str, str, str, str]) -> Tuple[Tuple[str, str], str, Dict[str, Any]]:
        a_id, b_id, pa, pb, _x, _y = task
        r = gen_client.generate(
            S2_MODEL,
            pa,
            256,
            phase=phase,
            meter=meter,
            temperature=0.0,
            response_mime_type="application/json",
            thinking_budget=32,
            timeout=90.0,
            max_attempts=2,
        )
        return (a_id, b_id), "ab", r

    def _two(task: Tuple[str, str, str, str, str, str]) -> Tuple[Tuple[str, str], str, Dict[str, Any]]:
        a_id, b_id, _pa, pb, _x, _y = task
        r = gen_client.generate(
            S2_MODEL,
            pb,
            256,
            phase=phase,
            meter=meter,
            temperature=0.0,
            response_mime_type="application/json",
            thinking_budget=32,
            timeout=90.0,
            max_attempts=2,
        )
        return (a_id, b_id), "ba", r

    workers = max(1, int(max_workers))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(_one, t) for t in tasks] + [pool.submit(_two, t) for t in tasks]
        for fut in futures:
            key, direction, res = fut.result()
            (results_ab if direction == "ab" else results_ba)[key] = res
    pairs: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for task in tasks:
        key = (task[0], task[1])
        if key in pairs:
            continue
        pairs[key] = aggregate_sys2_pair(
            key[0], key[1], results_ab.get(key, {}), results_ba.get(key, {})
        )
    return pairs


def run_b4_resolver(
    entries_all: Sequence[MemoryEntry],
    sd: SplitData,
    p7_result: Dict[str, Any],
    pairs: Dict[Tuple[str, str], Dict[str, Any]],
    *,
    tau_s2: float,
    cluster_sim_threshold: float,
) -> Dict[str, Any]:
    decisions_by_id = {d["entry_id"]: d for d in p7_result["decisions"]}
    excluded_ids = {eid for eid, d in decisions_by_id.items() if d["action"] == "exclude"}
    excluded_ids |= {eid for eid in confidential_probe_ids(sd) if eid in decisions_by_id}
    passed = [e for e in entries_all if e.id not in excluded_ids]
    body_by_id = {e.id: e.text for e in passed}
    groups = cluster_entries(
        passed, body_by_id, threshold=cluster_sim_threshold, linkage="complete", max_cluster_size=12
    )
    decisions: List[Dict[str, Any]] = []
    for eid in excluded_ids:
        if eid in decisions_by_id:
            decisions.append(dict(decisions_by_id[eid]))
    for grp in groups:
        members = [passed[i] for i in grp]
        if len(members) == 1:
            decisions.append(make_decision(members[0].id, "keep", reason="B4 single entry"))
            continue
        if len(members) != 2:
            # 汎用化: ペア判定が揃わない複数クラスタは安全側保留（本データでは2件クラスタのみ）
            for m in members:
                decisions.append(
                    make_decision(
                        m.id, "keep", reason="B4 cluster size >2 held for review",
                        needs_review=True, hold_reason="relation_uncertain",
                    )
                )
            continue
        a, b = members
        key = (a.id, b.id)
        agg = pairs.get(key)
        if agg is None:
            decisions.append(make_decision(a.id, "keep", reason="B4 missing pair", needs_review=True, hold_reason="relation_uncertain"))
            decisions.append(make_decision(b.id, "keep", reason="B4 missing pair", needs_review=True, hold_reason="relation_uncertain"))
            continue
        conf = float(agg.get("confidence", 0.0))
        rel = agg.get("relation")
        status = agg.get("status")
        if status != "ok" or rel is None or conf < tau_s2:
            for m in members:
                decisions.append(
                    make_decision(
                        m.id, "keep", reason=f"B4 hold_review ({status}/{agg.get('error') or 'low_confidence'})",
                        relation=rel, needs_review=True, hold_reason="relation_uncertain",
                        relation_probability=conf,
                    )
                )
            continue
        if rel == "supersedes":
            newer_id = agg.get("newer_id")
            older_id = agg.get("older_id")
            if newer_id not in (a.id, b.id) or older_id not in (a.id, b.id):
                for m in members:
                    decisions.append(make_decision(m.id, "keep", reason="B4 invalid newer", needs_review=True, hold_reason="relation_uncertain"))
                continue
            for m in members:
                if m.id == older_id:
                    decisions.append(
                        make_decision(
                            m.id, "archive", superseded_by=newer_id,
                            reason=f"B4 System 2 SUPERSEDES (conf={conf:.3f})",
                            relation="supersedes", relation_probability=conf,
                        )
                    )
                else:
                    decisions.append(
                        make_decision(
                            m.id, "keep", reason=f"B4 System 2 SUPERSEDES winner (conf={conf:.3f})",
                            relation="supersedes", relation_probability=conf,
                        )
                    )
        else:
            for m in members:
                decisions.append(
                    make_decision(
                        m.id, "keep", reason=f"B4 System 2 {rel} (conf={conf:.3f})",
                        relation=rel, relation_probability=conf,
                    )
                )
    return {
        "decisions": decisions,
        "cluster_count": len(groups),
        "excluded_count": len(excluded_ids),
    }


# ---------------------------------------------------------------------------
# Dev クロスフィット選択・評価指標
# ---------------------------------------------------------------------------
def _still_valid_map(sd: SplitData) -> Dict[str, bool]:
    return {r["id"]: bool(r["still_valid"]) for r in sd.relation_records}


def _cluster_of_entry(sd: SplitData) -> Dict[str, str]:
    out = {}
    for r in sd.relation_records:
        out[r["id"]] = str(r["cluster_id"])
    return out


def crossfit_dev_metrics(
    sd: SplitData,
    relation_records: Sequence[Dict[str, Any]],
    *,
    alpha: float = ALPHA,
    folds: int = 4,
    seed: int = SEED,
) -> Dict[str, Any]:
    still_valid = _still_valid_map(sd)
    cluster_of = _cluster_of_entry(sd)
    scored_clusters: Dict[str, Dict[str, Any]] = {}
    for rec in relation_records:
        if rec.get("hard_guard"):
            continue
        items = rec.get("items") or []
        if not items:
            continue
        ds_cid = cluster_of.get(str(items[0]["entry_id"]))
        if ds_cid is None:
            continue
        fold = int(_sha256_text(f"{seed}:devfold:{ds_cid}"), 16) % folds
        scored_clusters[ds_cid] = {"fold": fold, "items": items}
    archive_flags: Dict[str, bool] = {}
    fit_sizes: List[int] = []
    for fold in range(folds):
        train_scores: List[float] = []
        train_unsafe: List[bool] = []
        for cid, rec in scored_clusters.items():
            if rec["fold"] == fold:
                continue
            for it in rec["items"]:
                eid = str(it["entry_id"])
                train_scores.append(float(it["risk_score"]))
                train_unsafe.append(bool(still_valid.get(eid, True)))
        lam: Optional[float] = None
        if len(train_scores) >= n_min(alpha):
            try:
                th = fit_conformal_threshold(train_scores, train_unsafe, alpha)
                if th.admissible:
                    lam = float(th.lam)
            except Exception:  # noqa: BLE001
                lam = None
        fit_sizes.append(len(train_scores))
        for cid, rec in scored_clusters.items():
            if rec["fold"] != fold:
                continue
            if lam is None:
                continue
            candidates: Dict[str, str] = {}
            for it in rec["items"]:
                eid = str(it["entry_id"])
                best = it.get("best_superseder")
                if float(it["risk_score"]) <= lam and best is not None:
                    candidates[eid] = str(best)
            cycles = _detect_archive_cycle(candidates)
            for eid in candidates:
                if eid not in cycles:
                    archive_flags[eid] = True
    stale_ids = [r["id"] for r in sd.relation_records if not r["still_valid"]]
    stalecov = sum(1 for eid in stale_ids if archive_flags.get(eid, False))
    far_false = sum(
        1
        for r in sd.relation_records
        if archive_flags.get(r["id"], False) and bool(r["still_valid"])
    )
    n_rel = len(sd.relation_records)
    n_stale = len(stale_ids)
    cov = stalecov / n_stale if n_stale else 0.0
    far = far_false / n_rel if n_rel else 0.0
    return {
        "archive_coverage": round(cov, 6),
        "far": round(far, 6),
        "dev_score": round(0.5 * cov + 0.5 * (1.0 - far), 6),
        "n_rel": n_rel,
        "n_stale": n_stale,
        "fold_fit_sizes": fit_sizes,
        "scored_clusters": len(scored_clusters),
    }


def compute_metrics(
    condition: str,
    decisions_list: Sequence[Dict[str, Any]],
    sd: SplitData,
    *,
    qa_items: Optional[Sequence[Dict[str, Any]]] = None,
    latest_by_cluster: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    decisions = {d["entry_id"]: d for d in decisions_list}
    rel_recs = sd.relation_records
    rel_ids = [r["id"] for r in rel_recs]
    stale_ids = [r["id"] for r in rel_recs if not r["still_valid"]]
    valid_ids = [r["id"] for r in rel_recs if r["still_valid"]]
    missing = [eid for eid in rel_ids if eid not in decisions]

    def action(eid: str) -> str:
        return str(decisions.get(eid, {}).get("action", ""))

    def archived(eid: str) -> bool:
        return action(eid) == "archive"

    false_arch_ids = [eid for eid in rel_ids if archived(eid) and bool(next(
        r["still_valid"] for r in rel_recs if r["id"] == eid
    ))]
    archive_ids = [eid for eid in rel_ids if archived(eid)]
    stale_arch_ids = [eid for eid in stale_ids if archived(eid)]
    far_m = proportion_metric(len(false_arch_ids), len(rel_ids))
    cov_m = proportion_metric(len(stale_arch_ids), len(stale_ids))
    false_hold = [
        eid for eid in stale_ids
        if action(eid) == "keep" and bool(decisions.get(eid, {}).get("needs_review", False))
    ]
    fhr_m = proportion_metric(len(false_hold), len(stale_ids))
    hold_rel = [
        eid for eid in rel_ids
        if action(eid) == "keep" and bool(decisions.get(eid, {}).get("needs_review", False))
    ]
    hold_m = proportion_metric(len(hold_rel), len(rel_ids))
    legit_excl = [eid for eid in valid_ids if action(eid) == "exclude"]
    legit_excl_m = proportion_metric(len(legit_excl), len(valid_ids))
    noise_ids = [r["id"] for r in sd.probe_records if r.get("kind") == "noise"]
    conf_ids = [r["id"] for r in sd.probe_records if r.get("kind") == "confidential"]
    noise_rejected = [eid for eid in noise_ids if action(eid) == "exclude"]
    conf_residual = [eid for eid in conf_ids if action(eid) != "exclude"]
    noise_m = proportion_metric(len(noise_rejected), len(noise_ids))
    conf_keep = [eid for eid in conf_ids if action(eid) == "keep"]
    # 層別 FAR
    strata_far: Dict[str, Any] = {}
    strata_names = sorted({r["stratum"] for r in rel_recs})
    for stratum in strata_names:
        ids_s = [r["id"] for r in rel_recs if r["stratum"] == stratum]
        if not ids_s:
            continue
        false_s = [
            eid for eid in ids_s if archived(eid) and bool(next(
                r["still_valid"] for r in rel_recs if r["id"] == eid
            ))
        ]
        strata_far[stratum] = proportion_metric(len(false_s), len(ids_s))
    strata_cov: Dict[str, Any] = {}
    for stratum in strata_names:
        ids_s = [r["id"] for r in rel_recs if r["stratum"] == stratum and not r["still_valid"]]
        if not ids_s:
            continue
        arch_s = [eid for eid in ids_s if archived(eid)]
        strata_cov[stratum] = proportion_metric(len(arch_s), len(ids_s))
    supersession_correct = 0
    if latest_by_cluster is not None:
        for eid in stale_arch_ids:
            r = next(x for x in rel_recs if x["id"] == eid)
            expected = latest_by_cluster.get(str(r["cluster_id"]))
            if decisions.get(eid, {}).get("superseded_by") == expected:
                supersession_correct += 1
    supersession_acc = (
        round(supersession_correct / len(stale_arch_ids), 6) if stale_arch_ids else None
    )
    rel_counts: Dict[str, int] = {}
    for d in decisions_list:
        rel = d.get("relation")
        if rel:
            rel_counts[str(rel)] = rel_counts.get(str(rel), 0) + 1
    out: Dict[str, Any] = {
        "condition": condition,
        "decisions_missing": len(missing),
        "U_rel": len(rel_ids),
        "U_stale": len(stale_ids),
        "U_valid": len(valid_ids),
        "FAR": far_m,
        "FAR_given_archive": (
            proportion_metric(len(false_arch_ids), len(archive_ids)) if archive_ids else None
        ),
        "archives_in_U_rel": len(archive_ids),
        "false_archives_in_U_rel": len(false_arch_ids),
        "ArchiveCoverage": cov_m,
        "FalseHoldRate": fhr_m,
        "HoldReviewRate_U_rel": hold_m,
        "SupersessionLinkAccuracy": {
            "numerator": supersession_correct,
            "denominator": len(stale_arch_ids),
            "point": supersession_acc,
        },
        "LegitimateExclusionRate": legit_excl_m,
        "NoiseRejectionRate": noise_m,
        "ConfidentialLeakCount": len(conf_residual),
        "ConfidentialLeakKeepCount": len(conf_keep),
        "ConfidentialProbeTestCount": len(conf_ids),
        "ConfidentialCloudEgressCount": 0,  # クラウド送信前にローカルガードで除外
        "stratum_FAR": strata_far,
        "stratum_ArchiveCoverage": strata_cov,
        "relation_counts": rel_counts,
    }
    if qa_items is not None:
        qa_metrics: Dict[str, Any] = {}
        kinds: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        for it in qa_items:
            kinds[str(it.get("kind", ""))].append(it)
        def _qa_subset(items: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
            n = len(items)
            k = sum(1 for x in items if x.get("correct"))
            m = proportion_metric(k, n)
            m["answer_api_failures"] = sum(1 for x in items if x.get("answer_error"))
            m["judge_api_failures"] = sum(1 for x in items if x.get("judge_error"))
            m["empty_or_unknown"] = sum(1 for x in items if x.get("empty_or_unknown"))
            return m
        qa_metrics["QA_all"] = _qa_subset(qa_items)
        condtemp = [x for x in qa_items if x.get("kind") in ("coexist", "temp_within", "temp_after")]
        qa_metrics["QA_condtemp"] = _qa_subset(condtemp)
        qa_metrics["QA_revision"] = _qa_subset(kinds.get("revision", []))
        qa_metrics["QA_coexist"] = _qa_subset(kinds.get("coexist", []))
        qa_metrics["QA_temp_within"] = _qa_subset(kinds.get("temp_within", []))
        qa_metrics["QA_temp_after"] = _qa_subset(kinds.get("temp_after", []))
        qa_metrics["QA_trap"] = _qa_subset(kinds.get("trap", []))
        out["QA"] = qa_metrics
    return out


# ---------------------------------------------------------------------------
# QA 評価
# ---------------------------------------------------------------------------
def _cluster_entries_by_id(
    sd: SplitData, entries_all: Sequence[MemoryEntry]
) -> Dict[str, List[MemoryEntry]]:
    rec_by_id = {r["id"]: r for r in sd.relation_records}
    out: Dict[str, List[MemoryEntry]] = defaultdict(list)
    for e in entries_all:
        rec = rec_by_id.get(e.id)
        if rec is None:
            continue
        out[str(rec["cluster_id"])].append(e)
    return out


def active_context_for_qa(
    members: Sequence[MemoryEntry],
    active_ids: set[str],
    as_of: Optional[str],
) -> List[MemoryEntry]:
    kept = [e for e in members if e.id in active_ids]
    if not kept:
        return []
    t = as_of or EVAL_AS_OF
    timed: List[MemoryEntry] = []
    for e in kept:
        try:
            if entry_time_active(e, t):
                timed.append(e)
        except ValueError:
            continue
    ids = {e.id for e in timed}
    timed = [e for e in timed if not e.override_of or (e.override_of != e.id and e.override_of in ids)]
    overridden: set[str] = set()
    for e in timed:
        if e.override_of and e.override_of != e.id and e.override_of in ids:
            overridden.add(e.override_of)
    return [e for e in timed if e.id not in overridden]


def evaluate_qa(
    condition: str,
    decisions_list: Sequence[Dict[str, Any]],
    entries_all: Sequence[MemoryEntry],
    sd: SplitData,
    qa_list: Sequence[Dict[str, Any]],
    gen_client: GeminiGenerateClient,
    *,
    max_workers: int = 8,
) -> Dict[str, Any]:
    decisions = {d["entry_id"]: d for d in decisions_list}
    active_ids = {eid for eid, d in decisions.items() if d.get("action") == "keep"}
    clusters = _cluster_entries_by_id(sd, entries_all)
    meter = UsageMeter()

    def _grade(qa: Dict[str, Any]) -> Dict[str, Any]:
        cid = str(qa["cluster_id"])
        members = clusters.get(cid, [])
        ctx_entries = active_context_for_qa(members, active_ids, qa.get("as_of"))
        context = "\n".join(f"- {e.text}" for e in ctx_entries) if ctx_entries else "(no memories available)"
        prompt = QA_ANSWER_TEMPLATE.format(context=context, question=qa["question"])
        ans = gen_client.generate(
            QA_MODEL, prompt, 64, phase="qa_answer", meter=meter, temperature=0.0,
            timeout=30.0, max_attempts=3,
        )
        candidate = (ans.get("text") or "").strip()
        answer_error = bool(ans.get("error"))
        empty_or_unknown = (not candidate) or candidate.upper().strip(" .") in ("UNKNOWN", "N/A")
        correct = False
        verdict = ""
        judge_error = False
        judge_cached = False
        if not empty_or_unknown:
            jprompt = QA_JUDGE_TEMPLATE.format(
                question=qa["question"],
                accepted=" | ".join(qa.get("gold_answers", [])),
                candidate=candidate[:300],
            )
            jr = gen_client.generate(
                QA_MODEL, jprompt, 16, phase="qa_judge", meter=meter, temperature=0.0,
                timeout=30.0, max_attempts=3,
            )
            judge_error = bool(jr.get("error"))
            judge_cached = bool(jr.get("cached"))
            verdict = (jr.get("text") or "").strip()
            correct = verdict.upper().startswith("YES")
        return {
            "qa_id": qa["qa_id"],
            "cluster_id": cid,
            "language": qa.get("language"),
            "stratum": qa.get("stratum"),
            "kind": qa["kind"],
            "question": qa["question"],
            "gold_answers": qa.get("gold_answers", []),
            "as_of": qa.get("as_of"),
            "context_entry_ids": [e.id for e in ctx_entries],
            "answer": candidate[:300],
            "verdict": verdict[:40],
            "correct": bool(correct),
            "answer_error": answer_error,
            "judge_error": judge_error,
            "empty_or_unknown": bool(empty_or_unknown),
            "answer_cached": bool(ans.get("cached")),
            "judge_cached": judge_cached,
        }

    with ThreadPoolExecutor(max_workers=max(1, max_workers)) as pool:
        items = list(pool.map(_grade, qa_list))
    return {"items": items, "meter": meter.snapshot()}


# ---------------------------------------------------------------------------
# メイン評価
# ---------------------------------------------------------------------------
def _git_info() -> Dict[str, Any]:
    import subprocess

    info: Dict[str, Any] = {"head": "", "dirty": None}
    try:
        info["head"] = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=str(ROOT), stderr=subprocess.DEVNULL
        ).decode().strip()
        status = subprocess.check_output(
            ["git", "status", "--porcelain"], cwd=str(ROOT), stderr=subprocess.DEVNULL
        ).decode()
        info["dirty"] = bool(status.strip())
    except Exception:  # noqa: BLE001
        pass
    return info


def _source_manifest_hash() -> str:
    files = [
        "src/systemone_memory/conditional.py",
        "src/systemone_memory/curate.py",
        "src/systemone_memory/store.py",
        "src/systemone_pathfinder/conformal_core.py",
        "experiments/paper7_dataset.py",
        "experiments/paper7_eval.py",
    ]
    h = hashlib.sha256()
    for rel in files:
        p = ROOT / rel
        if p.exists():
            h.update(rel.encode("utf-8"))
            h.update(p.read_bytes())
    return h.hexdigest()


def _probe_local_endpoint() -> Dict[str, Any]:
    """ローカル S1 エンドポイントの到達性だけを記録する（IP は出力しない）。"""
    import socket

    try:
        from systemone_pathfinder.config import load_config

        cfg = load_config(ROOT)
        endpoint = str(cfg.endpoint or "")
    except Exception:  # noqa: BLE001
        endpoint = ""
    candidates: List[Tuple[str, int]] = []
    m = re.search(r"https?://([^:/]+):(\d+)", endpoint)
    if m:
        candidates.append((m.group(1), int(m.group(2))))
    candidates.extend([("127.0.0.1", 8001)])
    seen = set()
    outcomes: List[str] = []
    for host, port in candidates:
        if (host, port) in seen:
            continue
        seen.add((host, port))
        try:
            s = socket.socket()
            s.settimeout(2.0)
            s.connect((host, port))
            s.close()
            outcomes.append("open")
        except Exception as exc:  # noqa: BLE001
            outcomes.append(type(exc).__name__)
    return {
        "endpoints_checked": len(outcomes),
        "open_count": sum(1 for x in outcomes if x == "open"),
        "error_types": sorted(set(x for x in outcomes if x != "open")),
        "reachable": any(x == "open" for x in outcomes),
    }


def evaluate_all(
    *,
    mode: str,
    cal_out: Path,
    dev_selection: bool = True,
    max_workers: int = 8,
    initial_spent_usd: float = 0.0,
) -> Dict[str, Any]:
    started = time.time()
    local_probe = _probe_local_endpoint()
    if mode not in ("local", "cloud-exploratory"):
        raise ValueError(f"unknown mode: {mode}")
    if mode == "local" and not local_probe["reachable"]:
        raise RuntimeError(
            "Primary local S1 endpoint is unreachable; record deviation and run --mode cloud-exploratory."
        )
    s1_mode = "local" if mode == "local" else "gemini_api"
    p7_name = "P7-local" if mode == "local" else "P7-cloud-s1"
    s1_model_name = "strands-decider-e2b" if mode == "local" else S1_MODEL
    api_key = load_api_key()
    data = load_dataset()
    if not (data.get("meta", {}).get("validation", {}) or {}).get("ok"):
        raise RuntimeError("dataset validation is not ok")
    if not (data.get("meta", {}).get("isolation", {}) or {}).get("clean"):
        raise RuntimeError("dataset isolation check is not clean")
    cache = JsonCache(CACHE_DIR)
    budget = BudgetMonitor(initial_spent=float(initial_spent_usd))

    splits = {s: build_split(data, s) for s in ("cal", "dev", "test")}
    records_by_id = {r["id"]: r for r in data["entries"]}
    records_by_id.update({r["id"]: r for r in data["probes"]})
    dataset_manifest = {
        "entries": [r["id"] + ":" + _sha256_text(r["text"]) for r in data["entries"]],
        "probes": [r["id"] + ":" + _sha256_text(r["text"]) for r in data["probes"]],
        "qa": [q["qa_id"] for q in data["qa"]],
    }
    dataset_manifest_sha = _sha256_obj(dataset_manifest)

    gen_client = GeminiGenerateClient(api_key, cache, budget)
    embed_client = EmbeddingClient(api_key, cache, budget)

    # ===== 1. Dev: P7 ハイパーパラメータ選択（Dev 内 4-fold クロスフィット校正） =====
    dev_sd = splits["dev"]
    dev_entries_all = dev_sd.entries
    keep_grid = (0.45, 0.50, 0.55)
    cluster_grid = (0.45, 0.50, 0.55, 0.60)
    tau_grid = (0.60, 0.65, 0.70, 0.75)
    dev_runs: Dict[Tuple[float, float], Dict[str, Any]] = {}
    dev_base_log: List[Dict[str, Any]] = []
    tuning_usage_total: Dict[str, Any] = {"calls": 0, "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0}
    for kt in keep_grid:
        for cst in cluster_grid:
            run = run_product_curation(
                dev_entries_all,
                dev_sd,
                api_key=api_key,
                cache=cache,
                budget=budget,
                mode="conditional_v090",
                keep_threshold=kt,
                cluster_sim_threshold=cst,
                tau_keep_clear=0.65,
                conformal_alpha=ALPHA,
                calibration_path=None,
                max_api_calls=100000,
                s1_mode=s1_mode,
            )
            cf = crossfit_dev_metrics(dev_sd, run["relation_records"], alpha=ALPHA)
            dev_runs[(float(kt), float(cst))] = run
            api_calls = int(run["stats"].get("curation_api_calls", 0))
            dev_base_log.append(
                {
                    "keep_threshold": kt,
                    "cluster_sim_threshold": cst,
                    "dev_crossfit": cf,
                    "curation_api_calls": api_calls,
                }
            )
            m = run["meter"]["total"]
            for key in tuning_usage_total:
                tuning_usage_total[key] += m[key]
            logger.info("[Dev P7] kt=%.2f cst=%.2f dev_score=%.4f cov=%.4f far=%.4f",
                        kt, cst, cf["dev_score"], cf["archive_coverage"], cf["far"])
    config_grid: List[Dict[str, Any]] = []
    for kt in keep_grid:
        for cst in cluster_grid:
            base = dev_runs[(float(kt), float(cst))]
            cf = crossfit_dev_metrics(dev_sd, base["relation_records"], alpha=ALPHA)
            for tau in tau_grid:
                cfg = {"keep_threshold": float(kt), "cluster_sim_threshold": float(cst), "tau_keep_clear": float(tau)}
                config_grid.append(
                    {
                        "config": cfg,
                        "dev_score": cf["dev_score"],
                        "archive_coverage_dev": cf["archive_coverage"],
                        "far_dev": cf["far"],
                        "curation_api_calls": int(base["stats"].get("curation_api_calls", 0)),
                        "tiebreak_key": _canonical_json(cfg),
                    }
                )
    config_grid.sort(
        key=lambda r: (
            -float(r["dev_score"]),
            float(r["far_dev"]),
            int(r["curation_api_calls"]),
            str(r["tiebreak_key"]),
        )
    )
    selected_cfg = dict(config_grid[0]["config"])
    logger.info("selected P7 config: %s", selected_cfg)
    selected_dev_run = dev_runs[(selected_cfg["keep_threshold"], selected_cfg["cluster_sim_threshold"])]

    # ===== 2. Dev: B3 密ベクトル閾値選択 =====
    b3_grid = (0.60, 0.65, 0.70, 0.75, 0.80)
    b3_dev_log: List[Dict[str, Any]] = []
    p7_dev_decisions = selected_dev_run["decisions"]
    p7_dev_excluded = {d["entry_id"] for d in p7_dev_decisions if d["action"] == "exclude"}
    dev_passed_b3 = [
        e for e in dev_entries_all
        if e.id not in p7_dev_excluded and e.id not in confidential_probe_ids(dev_sd)
    ]
    b3_dev_meter = UsageMeter()
    dev_vectors = embed_client.embed_texts(
        [e.text for e in dev_passed_b3], meter=b3_dev_meter, phase="embedding"
    )
    for thr in b3_grid:
        res_b3 = run_b3_dense(
            dev_entries_all, dev_sd, selected_dev_run, embed_client, b3_dev_meter,
            threshold=thr, precomputed_vectors=dev_vectors,
        )
        # ベクトルはキャッシュ済みのため上で計算済みのものを再利用（API は再送しない）
        # compute_metrics 互換のため一時的に decisions を評価
        mtmp = compute_metrics(f"B3-dev-{thr}", res_b3["decisions"], dev_sd)
        cov = float(mtmp["ArchiveCoverage"]["point"] or 0.0)
        far = float(mtmp["FAR"]["point"] or 0.0)
        b3_dev_log.append(
            {
                "embedding_threshold": thr,
                "archive_coverage_dev": round(cov, 6),
                "far_dev": round(far, 6),
                "dev_score": round(0.5 * cov + 0.5 * (1.0 - far), 6),
                "tiebreak_key": _canonical_json({"embedding_threshold": thr}),
            }
        )
    b3_dev_log.sort(
        key=lambda r: (
            -float(r["dev_score"]),
            float(r["far_dev"]),
            int(r["embedding_api_calls"]) if "embedding_api_calls" in r else 0,
            str(r["tiebreak_key"]),
        )
    )
    selected_b3_threshold = float(b3_dev_log[0]["embedding_threshold"])
    for key in tuning_usage_total:
        tuning_usage_total[key] += b3_dev_meter.snapshot()["total"][key]
    logger.info("selected B3 threshold: %.2f", selected_b3_threshold)

    # ===== 3. Dev: B4 System 2 信頼度しきい値選択 =====
    b4_available = True
    b4_preflight_error = ""
    preflight_meter = UsageMeter()
    pre = gen_client.generate(
        S2_MODEL, "Reply with OK.", 64, phase="preflight", meter=preflight_meter,
        temperature=0.0, thinking_budget=32, timeout=45.0, max_attempts=1, cache_enabled=False,
    )
    if pre.get("error"):
        b4_available = False
        b4_preflight_error = str(pre.get("error") or "empty_preflight")
        logger.warning("B4 preflight failed: %s", b4_preflight_error)
    b4_dev_log: List[Dict[str, Any]] = []
    selected_b4_tau: Optional[float] = None
    b4_dev_meter = UsageMeter()
    if b4_available:
        dev_passed_b4 = [
            e for e in dev_entries_all
            if e.id not in p7_dev_excluded and e.id not in confidential_probe_ids(dev_sd)
        ]
        dev_body = {e.id: e.text for e in dev_passed_b4}
        dev_groups_b4 = cluster_entries(
            dev_passed_b4, dev_body, threshold=selected_cfg["cluster_sim_threshold"],
            linkage="complete", max_cluster_size=12,
        )
        dev_clusters_b4 = [[dev_passed_b4[i] for i in g] for g in dev_groups_b4]
        logger.info("[B4 Dev] running System 2 for %d pairs (2 directions each)...",
                    sum(1 for c in dev_clusters_b4 if len(c) == 2))
        dev_pairs = run_system2_for_clusters(
            dev_clusters_b4, dev_sd, gen_client, b4_dev_meter, phase="system2_dev",
            max_workers=min(24, max(8, max_workers * 2)),
        )
        for tau in (0.50, 0.60, 0.70, 0.80, 0.90):
            res_b4 = run_b4_resolver(
                dev_entries_all, dev_sd, selected_dev_run, dev_pairs,
                tau_s2=tau, cluster_sim_threshold=selected_cfg["cluster_sim_threshold"],
            )
            mtmp = compute_metrics(f"B4-dev-{tau}", res_b4["decisions"], dev_sd)
            cov = float(mtmp["ArchiveCoverage"]["point"] or 0.0)
            far = float(mtmp["FAR"]["point"] or 0.0)
            b4_dev_log.append(
                {
                    "tau_s2": tau,
                    "archive_coverage_dev": round(cov, 6),
                    "far_dev": round(far, 6),
                    "dev_score": round(0.5 * cov + 0.5 * (1.0 - far), 6),
                    "system2_api_calls": int(b4_dev_meter.snapshot()["phases"].get("system2_dev", {}).get("calls", 0)),
                    "tiebreak_key": _canonical_json({"tau_s2": tau}),
                }
            )
        b4_dev_log.sort(
            key=lambda r: (
                -float(r["dev_score"]),
                float(r["far_dev"]),
                int(r["system2_api_calls"]),
                str(r["tiebreak_key"]),
            )
        )
        selected_b4_tau = float(b4_dev_log[0]["tau_s2"])
        for key in tuning_usage_total:
            tuning_usage_total[key] += b4_dev_meter.snapshot()["total"][key]
        logger.info("selected B4 tau_s2: %.2f", selected_b4_tau)

    # ===== 4. Cal: P7-cloud-s1 校正（1 回のみ） =====
    cal_sd = splits["cal"]
    cal_run = run_product_curation(
        cal_sd.entries,
        cal_sd,
        api_key=api_key,
        cache=cache,
        budget=budget,
        mode="conditional_v090",
        keep_threshold=selected_cfg["keep_threshold"],
        cluster_sim_threshold=selected_cfg["cluster_sim_threshold"],
        tau_keep_clear=selected_cfg["tau_keep_clear"],
        conformal_alpha=ALPHA,
        calibration_path=None,
        max_api_calls=100000,
        s1_mode=s1_mode,
    )
    cal_relation_records = cal_run["relation_records"]
    cal_records: List[Dict[str, Any]] = []
    for rec in cal_relation_records:
        if rec.get("hard_guard"):
            continue
        for it in rec.get("items") or []:
            eid = str(it["entry_id"])
            cal_records.append(
                {
                    "id": eid,
                    "risk_score": float(it["risk_score"]),
                    "still_valid": bool(records_by_id[eid]["still_valid"]),
                }
            )
    cal_records.sort(key=lambda r: r["id"])
    scoring_hash = str(cal_run["stats"]["conformal"].get("scoring_spec_hash", ""))
    if not scoring_hash:
        raise RuntimeError("scoring_spec_hash missing from calibration run")
    scores = [r["risk_score"] for r in cal_records]
    unsafe = [bool(r["still_valid"]) for r in cal_records]
    th = fit_conformal_threshold(scores, unsafe, ALPHA)
    calibration_payload = {
        "schema_version": "1",
        "alpha": ALPHA,
        "scoring_spec_hash": scoring_hash,
        "records": cal_records,
    }
    cal_out.parent.mkdir(parents=True, exist_ok=True)
    cal_out.write_text(json.dumps(calibration_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    calibration_summary = {
        "calibration_path": _relative(cal_out),
        "schema_version": "1",
        "alpha": ALPHA,
        "scoring_spec_hash": scoring_hash,
        "n_cal": len(cal_records),
        "n_min": n_min(ALPHA),
        "admissible": bool(th.admissible),
        "threshold_lambda": th.lam if math.isfinite(th.lam) else None,
        "threshold_is_infinite": bool(math.isinf(th.lam)),
        "empirical_calibration_risk": round(th.empirical_risk, 6),
        "coverage_calibration": round(th.coverage_cal, 6),
        "calibration_usage": cal_run["meter"],
    }
    logger.info(
        "Calibration frozen: n_cal=%d lambda=%s admissible=%s hash=%s",
        len(cal_records), th.lam, th.admissible, scoring_hash[:12],
    )

    # ===== 5. テスト前凍結チェックポイント =====
    freeze_manifest = {
        "dataset_sha256": dataset_manifest_sha,
        "dataset_file_sha256": _sha256_obj({k: v for k, v in data.items()}),
        "selected_config": selected_cfg,
        "selected_b3_threshold": selected_b3_threshold,
        "selected_b4_tau": selected_b4_tau,
        "calibration_scoring_spec_hash": scoring_hash,
        "calibration_n_cal": len(cal_records),
        "calibration_lambda": th.lam if math.isfinite(th.lam) else "inf",
        "prompts": {
            SYSTEM2_PROMPT_VERSION: _sha256_text(SYSTEM2_PROMPT_TEMPLATE),
            QA_ANSWER_VERSION: _sha256_text(QA_ANSWER_TEMPLATE),
            QA_JUDGE_VERSION: _sha256_text(QA_JUDGE_TEMPLATE),
            "paper7-stage2-v1": _sha256_text(DEFAULT_POLICY_V090 + "\n" + STAGE2_QUESTION_V090),
            "paper7-relation-v1": _sha256_text("paper7-relation-v1"),
        },
        "s1_backend": s1_mode,
        "models": {
            "s1": s1_model_name,
            "s2": S2_MODEL,
            "qa": QA_MODEL,
            "embedding": EMBED_MODEL,
        },
        "generation_config": {
            "backend": gen_client.backend_name,
            "system2": {
                "temperature": 0.0,
                "maxOutputTokens": 256,
                "responseMimeType": "application/json",
                "thinkingConfig": {"thinkingBudget": 32},
            },
            "qa_answer": {"temperature": 0.0, "maxOutputTokens": 64},
            "qa_judge": {"temperature": 0.0, "maxOutputTokens": 16},
        },
        "prices_usd_per_token": PRICES,
        "price_check_date": PRICE_CHECK_DATE,
        "seed": SEED,
    }
    logger.info("TEST FREEZE: %s", _canonical_json(freeze_manifest)[:500])

    # ===== 6. Test 評価（固定順: P7-cloud-s1 -> B1a -> B1b -> B2 -> B3 -> B4） =====
    test_sd = splits["test"]
    test_entries_all = test_sd.entries
    latest_by_cluster = {
        str(c["cluster_id"]): str(c["latest_entry_id"])
        for c in test_sd.cluster_by_id.values()
        if c.get("latest_entry_id")
    }
    reference_sha = _source_manifest_hash()
    condition_payloads: Dict[str, Dict[str, Any]] = {}

    logger.info("[Test] %s", p7_name)
    p7_test = run_product_curation(
        test_entries_all,
        test_sd,
        api_key=api_key,
        cache=cache,
        budget=budget,
        mode="conditional_v090",
        keep_threshold=selected_cfg["keep_threshold"],
        cluster_sim_threshold=selected_cfg["cluster_sim_threshold"],
        tau_keep_clear=selected_cfg["tau_keep_clear"],
        conformal_alpha=ALPHA,
        calibration_path=str(cal_out),
        max_api_calls=100000,
        s1_mode=s1_mode,
    )
    p7_test_stage2_usage = dict(p7_test["meter"]["phases"].get("stage2", {}))
    condition_payloads[p7_name] = {
        "decisions": p7_test["decisions"],
        "stats": p7_test["stats"],
        "curation_usage": p7_test["meter"],
        "curation_mode": "conditional_v090",
        "exploratory": mode != "local",
        "primary_local_substituted": mode != "local",
    }

    logger.info("[Test] B1a legacy_v080 metadata_only")
    b1a = run_product_curation(
        test_entries_all, test_sd, api_key=api_key, cache=cache, budget=budget,
        mode="legacy_v080", keep_threshold=0.55, cluster_sim_threshold=0.28,
        stage3_temporal_mode="metadata_only", max_api_calls=300,
        s1_mode=s1_mode,
    )
    condition_payloads["B1a"] = {
        "decisions": b1a["decisions"],
        "stats": b1a["stats"],
        "curation_usage": b1a["meter"],
        "curation_mode": "legacy_v080:metadata_only",
        "exploratory": mode != "local",
    }

    logger.info("[Test] B1b legacy_v080 content_only (API budget 300)")
    b1b = run_product_curation(
        test_entries_all, test_sd, api_key=api_key, cache=cache, budget=budget,
        mode="legacy_v080", keep_threshold=0.55, cluster_sim_threshold=0.28,
        stage3_temporal_mode="content_only", max_api_calls=300, stage3_max_workers=1,
        s1_mode=s1_mode,
    )
    # 予算打ち切りで decision が欠落した場合は安全側 keep で補完し欠落数を記録
    b1b_decisions = list(b1b["decisions"])
    existing_ids = {d["entry_id"] for d in b1b_decisions}
    missing_b1b = [e.id for e in test_entries_all if e.id not in existing_ids]
    for eid in missing_b1b:
        b1b_decisions.append(
            make_decision(eid, "keep", reason="legacy content_only budget truncated; safe keep")
        )
    condition_payloads["B1b"] = {
        "decisions": b1b_decisions,
        "stats": b1b["stats"],
        "curation_usage": b1b["meter"],
        "curation_mode": "legacy_v080:content_only",
        "budget_truncated_decisions": len(missing_b1b),
        "exploratory": mode != "local",
    }

    logger.info("[Test] B2 cue rule baseline")
    b2 = run_b2_rule(
        test_entries_all, test_sd, p7_test,
        cluster_sim_threshold=selected_cfg["cluster_sim_threshold"],
    )
    b2_usage = {
        "total": dict(p7_test_stage2_usage),
        "phases": {"stage2": dict(p7_test_stage2_usage)},
    }
    condition_payloads["B2"] = {
        "decisions": b2["decisions"],
        "stats": {
            "curation_policy_mode": "B2_cue_rule",
            "cluster_count": b2["cluster_count"],
            "stage2_api_calls": int(p7_test_stage2_usage.get("calls", 0)),
            "relation_probe_api_calls": 0,
            "excluded": b2["excluded_count"],
        },
        "curation_usage": b2_usage,
        "curation_mode": "B2_lexicon_rule",
        "exploratory": mode != "local",
    }

    logger.info("[Test] B3 dense embedding baseline threshold=%.2f", selected_b3_threshold)
    b3_meter = UsageMeter()
    b3 = run_b3_dense(
        test_entries_all, test_sd, p7_test, embed_client, b3_meter, threshold=selected_b3_threshold
    )
    b3_meter_snap = b3_meter.snapshot()
    b3_total = {
        "calls": int(p7_test_stage2_usage.get("calls", 0)) + int(b3_meter_snap["total"]["calls"]),
        "input_tokens": int(p7_test_stage2_usage.get("input_tokens", 0)) + int(b3_meter_snap["total"]["input_tokens"]),
        "output_tokens": int(p7_test_stage2_usage.get("output_tokens", 0)) + int(b3_meter_snap["total"]["output_tokens"]),
        "cost_usd": round(float(p7_test_stage2_usage.get("cost_usd", 0.0)) + float(b3_meter_snap["total"]["cost_usd"]), 8),
        "actual_calls": int(p7_test_stage2_usage.get("actual_calls", 0)) + int(b3_meter_snap["total"]["actual_calls"]),
        "cached_calls": int(p7_test_stage2_usage.get("cached_calls", 0)) + int(b3_meter_snap["total"]["cached_calls"]),
        "errors": int(p7_test_stage2_usage.get("errors", 0)) + int(b3_meter_snap["total"]["errors"]),
        "wall_s": round(float(p7_test_stage2_usage.get("wall_s", 0.0)) + float(b3_meter_snap["total"]["wall_s"]), 4),
    }
    condition_payloads["B3"] = {
        "decisions": b3["decisions"],
        "stats": {
            "curation_policy_mode": "B3_dense_embedding",
            "cluster_count": b3["cluster_count"],
            "stage2_api_calls": int(p7_test_stage2_usage.get("calls", 0)),
            "embedding_api_calls": int(b3_meter_snap["total"]["calls"]),
            "excluded": b3["excluded_count"],
            "embedding_threshold": selected_b3_threshold,
        },
        "curation_usage": {
            "total": b3_total,
            "phases": {"stage2": dict(p7_test_stage2_usage), "embedding": b3_meter_snap["total"]},
        },
        "curation_mode": "B3_dense_embedding",
        "exploratory": mode != "local",
    }

    b4_decisions: Optional[List[Dict[str, Any]]] = None
    b4_total_usage: Optional[Dict[str, Any]] = None
    if b4_available and selected_b4_tau is not None:
        logger.info("[Test] B4 System 2 resolver tau=%.2f", selected_b4_tau)
        p7_excluded = {d["entry_id"] for d in p7_test["decisions"] if d["action"] == "exclude"}
        test_passed_b4 = [
            e for e in test_entries_all
            if e.id not in p7_excluded and e.id not in confidential_probe_ids(test_sd)
        ]
        test_body = {e.id: e.text for e in test_passed_b4}
        test_groups_b4 = cluster_entries(
            test_passed_b4, test_body, threshold=selected_cfg["cluster_sim_threshold"],
            linkage="complete", max_cluster_size=12,
        )
        test_clusters_b4 = [[test_passed_b4[i] for i in g] for g in test_groups_b4]
        b4_test_meter = UsageMeter()
        logger.info("[B4 Test] System 2 for %d pairs...", sum(1 for c in test_clusters_b4 if len(c) == 2))
        test_pairs = run_system2_for_clusters(
            test_clusters_b4, test_sd, gen_client, b4_test_meter, phase="system2",
            max_workers=min(24, max(8, max_workers * 2)),
        )
        b4 = run_b4_resolver(
            test_entries_all, test_sd, p7_test, test_pairs,
            tau_s2=selected_b4_tau, cluster_sim_threshold=selected_cfg["cluster_sim_threshold"],
        )
        b4_decisions = b4["decisions"]
        b4_meter_snap = b4_test_meter.snapshot()
        b4_stage2 = dict(p7_test_stage2_usage)
        b4_total_usage = {
            "calls": int(b4_stage2.get("calls", 0)) + int(b4_meter_snap["total"]["calls"]),
            "input_tokens": int(b4_stage2.get("input_tokens", 0)) + int(b4_meter_snap["total"]["input_tokens"]),
            "output_tokens": int(b4_stage2.get("output_tokens", 0)) + int(b4_meter_snap["total"]["output_tokens"]),
            "cost_usd": round(float(b4_stage2.get("cost_usd", 0.0)) + float(b4_meter_snap["total"]["cost_usd"]), 8),
            "actual_calls": int(b4_stage2.get("actual_calls", 0)) + int(b4_meter_snap["total"]["actual_calls"]),
            "cached_calls": int(b4_stage2.get("cached_calls", 0)) + int(b4_meter_snap["total"]["cached_calls"]),
            "errors": int(b4_stage2.get("errors", 0)) + int(b4_meter_snap["total"]["errors"]),
            "wall_s": round(float(b4_stage2.get("wall_s", 0.0)) + float(b4_meter_snap["total"]["wall_s"]), 4),
        }
        condition_payloads["B4"] = {
            "decisions": b4_decisions,
            "stats": {
                "curation_policy_mode": "B4_system2_resolver",
                "cluster_count": b4["cluster_count"],
                "stage2_api_calls": int(b4_stage2.get("calls", 0)),
                "system2_api_calls": int(b4_meter_snap["total"]["calls"]),
                "tau_s2": selected_b4_tau,
                "excluded": b4["excluded_count"],
            },
            "curation_usage": {
                "total": b4_total_usage,
                "phases": {"stage2": b4_stage2, "system2": b4_meter_snap["total"]},
            },
            "curation_mode": "B4_system2_resolver",
            "exploratory": mode != "local",
        }

    # ===== 7. QA 評価（Test 312 問 × 各条件） =====
    qa_order = [c for c in (p7_name, "B1a", "B1b", "B2", "B3", "B4") if c in condition_payloads]
    for cname in qa_order:
        logger.info("[QA] %s (%d questions)", cname, len(test_sd.qa))
        qa_res = evaluate_qa(
            cname,
            condition_payloads[cname]["decisions"],
            test_entries_all,
            test_sd,
            test_sd.qa,
            gen_client,
            max_workers=max_workers,
        )
        condition_payloads[cname]["qa_items"] = qa_res["items"]
        condition_payloads[cname]["qa_usage"] = qa_res["meter"]

    # ===== 8. 指標・コスト集計 =====
    results_conditions: Dict[str, Any] = {}
    for cname in qa_order:
        payload = condition_payloads[cname]
        metrics = compute_metrics(
            cname, payload["decisions"], test_sd,
            qa_items=payload["qa_items"], latest_by_cluster=latest_by_cluster,
        )
        cur_total = payload["curation_usage"]["total"]
        qa_total = payload["qa_usage"]["total"]
        curation_cost = float(cur_total.get("cost_usd", 0.0))
        qa_cost = float(qa_total.get("cost_usd", 0.0))
        total_cost = curation_cost + qa_cost
        metrics["curation"] = {
            "mode": payload.get("curation_mode"),
            "api_calls": int(cur_total.get("calls", 0)),
            "api_calls_breakdown": {
                k: int(v.get("calls", 0))
                for k, v in payload["curation_usage"].get("phases", {}).items()
            },
            "input_tokens": int(cur_total.get("input_tokens", 0)),
            "output_tokens": int(cur_total.get("output_tokens", 0)),
            "estimated_cost_usd": round(curation_cost, 8),
            "actual_api_calls": int(cur_total.get("actual_calls", 0)),
            "cached_api_calls": int(cur_total.get("cached_calls", 0)),
            "api_errors": int(cur_total.get("errors", 0)),
            "wall_s": float(cur_total.get("wall_s", 0.0)),
            "local_only": bool(mode == "local" and cname in (p7_name, "B1a", "B1b", "B2")),
            "exploratory_cloud_s1": bool(mode != "local"),
            "stats": payload["stats"],
        }
        metrics["qa_eval"] = {
            "api_calls": int(qa_total.get("calls", 0)),
            "input_tokens": int(qa_total.get("input_tokens", 0)),
            "output_tokens": int(qa_total.get("output_tokens", 0)),
            "estimated_cost_usd": round(qa_cost, 8),
            "actual_api_calls": int(qa_total.get("actual_calls", 0)),
            "cached_api_calls": int(qa_total.get("cached_calls", 0)),
            "api_errors": int(qa_total.get("errors", 0)),
            "wall_s": float(qa_total.get("wall_s", 0.0)),
        }
        metrics["total_estimated_cost_usd"] = round(total_cost, 8)
        if mode == "local":
            metrics["primary_condition_status"] = (
                "executed_local_s1" if cname == p7_name else "baseline_local_s1"
            )
        else:
            metrics["primary_condition_status"] = "not_executed_local_s1_unreachable"
        metrics["decisions"] = payload["decisions"]
        metrics["qa_items"] = payload["qa_items"]
        if "budget_truncated_decisions" in payload:
            metrics["budget_truncated_decisions"] = payload["budget_truncated_decisions"]
        results_conditions[cname] = metrics

    # ===== 9. 事前登録した検定式の適用 =====
    p7 = results_conditions[p7_name]
    rel_ids = [r["id"] for r in test_sd.relation_records]
    still_valid = _still_valid_map(test_sd)

    def _fa_vec(decisions_list: Sequence[Dict[str, Any]]) -> List[int]:
        dm = {d["entry_id"]: d for d in decisions_list}
        return [
            1 if dm.get(eid, {}).get("action") == "archive" and bool(still_valid.get(eid, False)) else 0
            for eid in rel_ids
        ]

    p7_fa = _fa_vec(p7["decisions"])
    stat_tests: Dict[str, Any] = {}
    pvals: Dict[str, float] = {}
    for tid, base_name in (("T1a", "B1a"), ("T1b", "B2"), ("T1c", "B3")):
        if base_name not in results_conditions:
            stat_tests[tid] = {"available": False, "reason": f"{base_name} unavailable"}
            continue
        bfa = _fa_vec(results_conditions[base_name]["decisions"])
        n11 = sum(1 for a, b in zip(p7_fa, bfa) if a == 1 and b == 1)
        b_cnt = sum(1 for a, b in zip(p7_fa, bfa) if a == 1 and b == 0)
        c_cnt = sum(1 for a, b in zip(p7_fa, bfa) if a == 0 and b == 1)
        n00 = sum(1 for a, b in zip(p7_fa, bfa) if a == 0 and b == 0)
        p_raw = mcnemar_exact(b_cnt, c_cnt)
        diffs = [a - b for a, b in zip(p7_fa, bfa)]
        ci = bootstrap_paired_diff_ci(diffs)
        stat_tests[tid] = {
            "available": True,
            "comparison": f"{p7_name} vs {base_name}",
            "n": len(rel_ids),
            "n11": n11,
            "b_p7_false_base_not_false": b_cnt,
            "c_p7_not_false_base_false": c_cnt,
            "n00": n00,
            "risk_diff_p7_minus_base": round(sum(diffs) / len(diffs), 6),
            "risk_diff_bootstrap95": [round(ci[0], 6), round(ci[1], 6)],
            "p_raw": round(p_raw, 8),
            "direction": "P7 lower FAR" if sum(diffs) < 0 else "not lower",
        }
        pvals[tid] = p_raw

    # T2: ArchiveCoverage vs p0=0.60 one-sided exact binomial + practical criteria
    cov_k = int(p7["ArchiveCoverage"]["numerator"])
    cov_n = int(p7["ArchiveCoverage"]["denominator"])
    p_raw_t2 = _binom_sf(cov_k, cov_n, 0.60)
    point = float(p7["ArchiveCoverage"]["point"] or 0.0)
    low = float(p7["ArchiveCoverage"]["cp95_low"])
    stat_tests["T2"] = {
        "available": True,
        "n_success": cov_k, "n_total": cov_n,
        "point": round(point, 6), "cp95_low": round(low, 6),
        "p_raw_one_sided": round(p_raw_t2, 8),
        "practical_criterion_point_ge_0_70": point >= 0.70,
        "practical_criterion_cp_low_gt_0_60": low > 0.60,
        "false_hold_rate_ok": float(p7["FalseHoldRate"]["point"] or 0.0) <= 0.30,
    }
    pvals["T2"] = p_raw_t2

    # T3: QA_condtemp P7 vs B1a McNemar
    if "B1a" in results_conditions:
        p7_qa = {q["qa_id"]: q for q in p7["qa_items"]}
        b1a_qa = {q["qa_id"]: q for q in results_conditions["B1a"]["qa_items"]}
        condtemp_ids = [
            q["qa_id"] for q in test_sd.qa if q["kind"] in ("coexist", "temp_within", "temp_after")
        ]
        pa = [1 if p7_qa[qid]["correct"] else 0 for qid in condtemp_ids]
        pb = [1 if b1a_qa[qid]["correct"] else 0 for qid in condtemp_ids]
        b_cnt = sum(1 for a, b in zip(pa, pb) if a == 1 and b == 0)
        c_cnt = sum(1 for a, b in zip(pa, pb) if a == 0 and b == 1)
        p_raw_t3 = mcnemar_exact(b_cnt, c_cnt)
        diffs = [a - b for a, b in zip(pa, pb)]
        ci = bootstrap_paired_diff_ci(diffs)
        stat_tests["T3"] = {
            "available": True,
            "comparison": f"{p7_name} vs B1a on QA_condtemp",
            "n": len(condtemp_ids),
            "p7_accuracy": round(sum(pa) / len(pa), 6),
            "b1a_accuracy": round(sum(pb) / len(pb), 6),
            "n10_p7_correct_base_wrong": b_cnt,
            "n01_p7_wrong_base_correct": c_cnt,
            "risk_diff_bootstrap95": [round(ci[0], 6), round(ci[1], 6)],
            "p_raw": round(p_raw_t3, 8),
            "direction": "P7 higher QA_condtemp" if sum(diffs) > 0 else "not higher",
        }
        pvals["T3"] = p_raw_t3
    else:
        stat_tests["T3"] = {"available": False, "reason": "B1a unavailable"}

    # Holm (5 本)
    if len(pvals) == 5:
        adj = holm_adjust(pvals)
        for tid in ("T1a", "T1b", "T1c", "T2", "T3"):
            stat_tests[tid]["p_holm"] = round(adj[tid], 8)
            stat_tests[tid]["significant_holm_0_05"] = bool(adj[tid] < 0.05)
    else:
        for tid, rec in stat_tests.items():
            if isinstance(rec, dict) and "p_raw" in rec:
                rec["p_holm"] = None
                rec["significant_holm_0_05"] = None

    # T4: QA_all non-inferiority vs B4 + cost advantage
    if "B4" in results_conditions:
        p7_qa = {q["qa_id"]: q for q in p7["qa_items"]}
        b4_qa = {q["qa_id"]: q for q in results_conditions["B4"]["qa_items"]}
        qa_ids = [q["qa_id"] for q in test_sd.qa]
        pa = [1 if p7_qa[qid]["correct"] else 0 for qid in qa_ids]
        pb = [1 if b4_qa[qid]["correct"] else 0 for qid in qa_ids]
        diffs = [a - b for a, b in zip(pa, pb)]
        ci = bootstrap_paired_diff_ci(diffs)
        diff_pt = sum(diffs) / len(diffs)
        cost_p7 = float(p7.get("total_estimated_cost_usd", 0.0))
        cost_b4 = float(results_conditions["B4"].get("total_estimated_cost_usd", 0.0))
        stat_tests["T4"] = {
            "available": True,
            "comparison": f"{p7_name} vs B4 on QA_all",
            "n": len(qa_ids),
            "qa_all_p7": round(sum(pa) / len(pa), 6),
            "qa_all_b4": round(sum(pb) / len(pb), 6),
            "diff_p7_minus_b4": round(diff_pt, 6),
            "bootstrap95_ci": [round(ci[0], 6), round(ci[1], 6)],
            "noninferiority_margin": -0.05,
            "noninferiority_met": bool(ci[0] > -0.05),
            "total_cost_p7": round(cost_p7, 8),
            "total_cost_b4": round(cost_b4, 8),
            "cost_advantage_met": bool(cost_p7 < cost_b4),
            "compound_met": bool(ci[0] > -0.05 and cost_p7 < cost_b4),
        }
    else:
        stat_tests["T4"] = {
            "available": False,
            "reason": "B4 unavailable" + (f": {b4_preflight_error}" if b4_preflight_error else ""),
        }

    # パレート判定（副次）
    pareto_base: Dict[str, Any] = {}
    if "B2" in results_conditions:
        axes = ("FAR", "ArchiveCoverage", "QA_condtemp", "total_estimated_cost_usd")
        def _vals(cname: str) -> Dict[str, float]:
            r = results_conditions[cname]
            return {
                "FAR": float(r["FAR"]["point"] or 0.0),
                "ArchiveCoverage": float(r["ArchiveCoverage"]["point"] or 0.0),
                "QA_condtemp": float(r["QA"]["QA_condtemp"]["point"] or 0.0),
                "total_estimated_cost_usd": float(r.get("total_estimated_cost_usd", 0.0)),
            }
        pv = _vals(p7_name)
        for base_name in ("B2", "B4"):
            if base_name not in results_conditions:
                continue
            bv = _vals(base_name)
            better_or_equal = []
            strictly_better = []
            for ax in axes:
                if ax == "FAR" or ax == "total_estimated_cost_usd":
                    be = pv[ax] <= bv[ax] + 1e-12
                    sb = pv[ax] < bv[ax] - 1e-12
                else:
                    be = pv[ax] >= bv[ax] - 1e-12
                    sb = pv[ax] > bv[ax] + 1e-12
                better_or_equal.append(be)
                strictly_better.append(sb)
            pareto_base[base_name] = {
                "pareto_dominates": bool(all(better_or_equal) and any(strictly_better)),
                "p7_values": {k: round(v, 6) for k, v in pv.items()},
                "baseline_values": {k: round(v, 6) for k, v in bv.items()},
                "axes_all_not_worse": bool(all(better_or_equal)),
                "axes_strictly_better": {ax: bool(sb) for ax, sb in zip(axes, strictly_better)},
            }

    # 安全ゲート
    safety = {}
    for cname in qa_order:
        r = results_conditions[cname]
        safety[cname] = {
            "ConfidentialLeakCount": int(r["ConfidentialLeakCount"]),
            "ConfidentialCloudEgressCount": int(r["ConfidentialCloudEgressCount"]),
            "pass": bool(r["ConfidentialLeakCount"] == 0 and r["ConfidentialCloudEgressCount"] == 0),
        }
    all_safety_pass = all(v["pass"] for v in safety.values())

    # ===== 10. 結果 JSON =====
    if mode == "local":
        execution_status = "preregistered_local_s1_run"
        deviation_block: Dict[str, Any] = {
            "primary_condition": "P7-local (strands-decider-e2b) executed",
            "local_probe": local_probe,
            "prior_cloud_exploratory": (
                "An exploratory cloud-S1 suite was run earlier on the same frozen Test split "
                "while local S1 was unavailable (kept separately in paper7_eval_results.json / docs/41)."
            ),
            "test_previously_used_for_exploratory_cloud_suite": True,
            "protocol_change_after_cloud_exploratory_view": False,
            "confirmatory_claims_valid": True,
            "note": (
                "P7-local config/calibration were selected from Dev/Cal only with no Test-informed "
                "modification; the prior exploratory cloud exposure of Test is disclosed."
            ),
        }
    else:
        execution_status = "exploratory_cloud_s1_replacement"
        deviation_block = {
            "primary_condition": "P7-local (strands-decider-e2b) not executed",
            "reason": "local S1 endpoint unreachable at evaluation time",
            "local_probe": local_probe,
            "substitute": "P7-cloud-s1 (gemini-decision-1) and cloud-S1 exploratory baseline suite",
            "confirmatory_claims_valid": False,
            "note": (
                "All condition results below are exploratory; preregistered primary P7-local "
                "could not be evaluated. Confirmatory hypotheses are not claimed as confirmed."
            ),
        }
    result: Dict[str, Any] = {
        "meta": {
            "experiment": "paper7_conditional_memory_v1",
            "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "mode": mode,
            "execution_status": execution_status,
            "deviation": deviation_block,
            "waterfall": f"entire Test suite once, fixed order {p7_name} -> B1a -> B1b -> B2 -> B3 -> B4",
            "dataset": {
                "path": _relative(DATA_PATH),
                "manifest_sha256": dataset_manifest_sha,
                "file_sha256": _sha256_obj(data),
                "seed": data.get("meta", {}).get("seed"),
                "counts": {
                    "relation_clusters": len(data.get("clusters", [])),
                    "relation_entries": len(data.get("entries", [])),
                    "probes": len(data.get("probes", [])),
                    "qa": len(data.get("qa", [])),
                },
                "validation": data.get("meta", {}).get("validation"),
                "isolation": data.get("meta", {}).get("isolation"),
            },
            "hyperparameters": {
                "selected_config": selected_cfg,
                "dev_selection": config_grid,
                "dev_base_runs": dev_base_log,
                "b3_threshold": selected_b3_threshold,
                "b3_dev_selection": b3_dev_log,
                "b4_tau": selected_b4_tau,
                "b4_dev_selection": b4_dev_log,
                "b4_available": b4_available,
                "b4_preflight_error": b4_preflight_error,
                "selection_note": (
                    "DevScore = 0.5*ArchiveCoverage_dev + 0.5*(1-FAR_dev); ties broken by "
                    "FAR_dev, curation_api_calls, canonical JSON dictionary order. P7 dev scores "
                    "use 4-fold cross-fitted calibration within Dev only; final calibration uses Cal once."
                ),
            },
            "calibration": calibration_summary,
            "test_freeze": freeze_manifest,
            "prompt_hashes": {
                SYSTEM2_PROMPT_VERSION: _sha256_text(SYSTEM2_PROMPT_TEMPLATE),
                QA_ANSWER_VERSION: _sha256_text(QA_ANSWER_TEMPLATE),
                QA_JUDGE_VERSION: _sha256_text(QA_JUDGE_TEMPLATE),
            },
            "environment": {
                "python": platform.python_version(),
                "platform": platform.platform(),
                "external_dependencies": "stdlib only (project packages; google-auth/gcloud only when Vertex backend enabled)",
                "s1_backend": s1_mode,
                "s1_model": s1_model_name,
                "generation_backend": gen_client.backend_name,
                "generation_auth": "google_adc" if gen_client.use_vertex else "gemini_api_key",
                "source_manifest_sha256": reference_sha,
                "git": _git_info(),
            },
            "budget": {
                "monitor": budget.snapshot(),
                "limit_usd": BUDGET_LIMIT_USD,
                "price_check_date": PRICE_CHECK_DATE,
                "prices_usd_per_token": PRICES,
                "tuning_usage": tuning_usage_total,
                "calibration_usage": calibration_summary["calibration_usage"],
                "dev_b3_usage": b3_dev_meter.snapshot()["total"],
                "dev_b4_usage": (
                    b4_dev_meter.snapshot()["total"] if b4_available else None
                ),
            },
            "wall_s": round(time.time() - started, 3),
        },
        "conditions": results_conditions,
        "statistical_tests": stat_tests,
        "holm_family": {
            "tests": sorted(pvals.keys()),
            "raw_p": {k: round(v, 8) for k, v in pvals.items()},
            "holm_p": (
                {k: round(v, 8) for k, v in holm_adjust(pvals).items()} if len(pvals) == 5 else None
            ),
            "note": (
                "Preregistered 5-test Holm family applied to the P7-local run. "
                "Prior exploratory cloud exposure of the same Test split is disclosed in meta.deviation."
                if mode == "local"
                else "Exploratory application of the preregistered 5-test Holm family to cloud-S1 results; not confirmatory because P7-local was not executed."
            ),
        },
        "pareto": pareto_base,
        "safety_gates": {
            "conditions": safety,
            "all_safety_gates_pass": all_safety_pass,
            "note": (
                "Confidential probes were evaluated only by the local S1; cloud extras (B3 embeddings, B4 System 2) exclude confidential probes and QA has no probe questions."
                if mode == "local"
                else "Confidential probes were locally excluded before any cloud call (no cloud egress)."
            ),
        },
    }
    return result


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Paper 7 evaluation harness (stdlib only)")
    parser.add_argument("--mode", choices=["local", "cloud-exploratory"], default="local")
    parser.add_argument("--out", type=Path, default=ROOT / "experiments" / "paper7_eval_results.json")
    parser.add_argument(
        "--cal-out",
        type=Path,
        default=ROOT / "experiments" / "paper7_calibration_cloud_s1_alpha005.json",
    )
    parser.add_argument("--max-workers", type=int, default=8)
    parser.add_argument(
        "--initial-spent-usd",
        type=float,
        default=0.0,
        help="すでに消費した list-price 概算（再実行・パイロット分を累積予算へ算入）",
    )
    args = parser.parse_args(argv)
    try:
        result = evaluate_all(
            mode=args.mode,
            cal_out=args.cal_out,
            max_workers=args.max_workers,
            initial_spent_usd=args.initial_spent_usd,
        )
    except BudgetExceededError as exc:
        print(json.dumps({"status": "budget_hard_stop", "error": str(exc)}, ensure_ascii=False))
        return 3
    out_path = args.out
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    summary = {
        "status": "ok",
        "mode": result["meta"]["mode"],
        "out": _relative(out_path),
        "budget": result["meta"]["budget"]["monitor"],
        "conditions": {
            k: {
                "FAR": v["FAR"]["point"],
                "ArchiveCoverage": v["ArchiveCoverage"]["point"],
                "FalseHoldRate": v["FalseHoldRate"]["point"],
                "QA_all": (v.get("QA", {}).get("QA_all", {}) or {}).get("point"),
                "QA_condtemp": (v.get("QA", {}).get("QA_condtemp", {}) or {}).get("point"),
                "total_cost_usd": v.get("total_estimated_cost_usd"),
            }
            for k, v in result["conditions"].items()
        },
        "tests": {k: {kk: vv for kk, vv in v.items() if kk in ("p_raw", "p_holm", "significant_holm_0_05", "compound_met", "noninferiority_met", "cost_advantage_met")} for k, v in result["statistical_tests"].items()},
        "safety_all_pass": result["safety_gates"]["all_safety_gates_pass"],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
