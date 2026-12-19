# -*- coding: utf-8 -*-
"""Paper 8 評価ハーネス用の事前凍結レート制限・リトライ・予算モニタ（stdlib のみ）。

docs/47 §4 / §5 の凍結値を実装する。評価ハーネス本体から独立して単体テスト可能。
"""

from __future__ import annotations

import hashlib
import math
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterator, Optional

# docs/47 §4.1 凍結値
GENERATIVE_CONCURRENCY = 2
EMBEDDING_CONCURRENCY = 3
MAX_RETRIES = 6
RETRYABLE_STATUS_CODES = (429, 500, 502, 503, 504)
BUDGET_LIMIT_USD = 2.50

BUCKET_QA = {"capacity": 6.0, "refill_per_sec": 1.5}
BUCKET_S2 = {"capacity": 4.0, "refill_per_sec": 1.0}
BUCKET_EMBED = {"capacity": 6.0, "refill_per_sec": 2.0}


class TokenBucket:
    """スレッド安全なリクエスト数トークンバケット。

    ``clock`` / ``sleeper`` を注入して単体テストで決定的に検証できる。
    """

    def __init__(
        self,
        capacity: float,
        refill_per_sec: float,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        if capacity <= 0 or refill_per_sec <= 0:
            raise ValueError("capacity and refill_per_sec must be > 0")
        self.capacity = float(capacity)
        self.refill_per_sec = float(refill_per_sec)
        self._clock = clock
        self._sleeper = sleeper
        self._tokens = float(capacity)
        self._last = float(clock())
        self._lock = threading.Lock()
        self.total_wait_sec = 0.0

    def _refill_locked(self, now: float) -> None:
        elapsed = max(0.0, now - self._last)
        self._last = now
        self._tokens = min(self.capacity, self._tokens + elapsed * self.refill_per_sec)

    def acquire(self, tokens: float = 1.0) -> float:
        """トークンを取得する（不足時は sleeper で待つ）。待機秒数を返す。"""
        need = float(tokens)
        if need <= 0:
            return 0.0
        waited_total = 0.0
        while True:
            with self._lock:
                now = float(self._clock())
                self._refill_locked(now)
                if self._tokens >= need:
                    self._tokens -= need
                    self.total_wait_sec += waited_total
                    return waited_total
                deficit = need - self._tokens
                wait = deficit / self.refill_per_sec
            if wait > 0:
                self._sleeper(wait)
                waited_total += wait

    def available(self) -> float:
        with self._lock:
            self._refill_locked(float(self._clock()))
            return self._tokens


@dataclass(frozen=True)
class FrozenBucketSpec:
    name: str
    capacity: float
    refill_per_sec: float


FROZEN_BUCKETS = (
    FrozenBucketSpec("gemini-3.5-flash-lite", **BUCKET_QA),
    FrozenBucketSpec("gemini-3.8-flash", **BUCKET_S2),
    FrozenBucketSpec("gemini-embedding-2", **BUCKET_EMBED),
)


def jittered_backoff_seconds(
    call_key: str,
    model: str,
    task_class: str,
    retry_number: int,
    *,
    retry_after_sec: Optional[float] = None,
) -> float:
    """docs/47 §4.1 のジッター付き指数バックオフ（r=1..6）を返す。"""
    r = int(retry_number)
    if r < 1 or r > MAX_RETRIES:
        raise ValueError(f"retry_number must be in 1..{MAX_RETRIES}")
    base = min(30.0, 2.0 * (2.0 ** (r - 1)))
    digest = hashlib.sha256(f"{call_key}|{model}|{task_class}|attempt-{r}".encode("utf-8")).hexdigest()
    u = int(digest[:16], 16) / float(2**64)
    delay = base * (0.5 + 0.5 * u)
    if retry_after_sec is not None:
        try:
            ra = float(retry_after_sec)
        except (TypeError, ValueError):
            ra = 0.0
        if math.isfinite(ra) and ra > 0:
            delay = max(delay, min(60.0, ra))
    return delay


def should_retry_status(status_code: int) -> bool:
    return int(status_code) in RETRYABLE_STATUS_CODES


class ConcurrencyLimiter:
    """同時実行数上限を保証する薄いセマフォラッパ。"""

    def __init__(self, max_in_flight: int) -> None:
        if int(max_in_flight) < 1:
            raise ValueError("max_in_flight must be >= 1")
        self.max_in_flight = int(max_in_flight)
        self._sem = threading.Semaphore(self.max_in_flight)
        self._active = 0
        self.max_observed = 0
        self._lock = threading.Lock()

    @contextmanager
    def slot(self) -> Iterator[None]:
        self._sem.acquire()
        with self._lock:
            self._active += 1
            self.max_observed = max(self.max_observed, self._active)
        try:
            yield
        finally:
            with self._lock:
                self._active -= 1
            self._sem.release()


class BudgetExceededError(RuntimeError):
    """予算ハードストップ（超過前に停止）。"""


class BudgetMonitor:
    """予約→確定方式の予算モニタ（スレッド安全）。"""

    def __init__(self, limit_usd: float = BUDGET_LIMIT_USD) -> None:
        if not math.isfinite(float(limit_usd)) or float(limit_usd) <= 0:
            raise ValueError("limit_usd must be > 0")
        self.limit_usd = float(limit_usd)
        self._lock = threading.Lock()
        self.spent_usd = 0.0
        self.reserved_usd = 0.0
        self._next_id = 0
        self._reservations: Dict[int, Dict[str, Any]] = {}
        self.settled_count = 0
        self.released_count = 0
        self.events: list[Dict[str, Any]] = []

    def reserve(self, estimate_usd: float, label: str) -> int:
        est = float(estimate_usd)
        if not math.isfinite(est) or est < 0:
            raise ValueError("estimate_usd must be finite and >= 0")
        with self._lock:
            projected = self.spent_usd + self.reserved_usd + est
            if projected > self.limit_usd + 1e-12:
                raise BudgetExceededError(
                    f"budget hard stop before {label}: spent={self.spent_usd:.6f} "
                    f"reserved={self.reserved_usd:.6f} estimate={est:.6f} limit={self.limit_usd:.2f}"
                )
            rid = self._next_id
            self._next_id += 1
            self.reserved_usd += est
            self._reservations[rid] = {"label": label, "reserved": est, "created": time.time()}
            return rid

    def release(self, reservation_id: int) -> None:
        with self._lock:
            entry = self._reservations.pop(int(reservation_id), None)
            if entry is None:
                return
            self.reserved_usd = max(0.0, self.reserved_usd - float(entry["reserved"]))
            self.released_count += 1

    def settle(self, reservation_id: int, actual_usd: float, label: str = "") -> float:
        actual = float(actual_usd)
        if not math.isfinite(actual) or actual < 0:
            raise ValueError("actual_usd must be finite and >= 0")
        with self._lock:
            entry = self._reservations.pop(int(reservation_id), None)
            if entry is None:
                raise KeyError(f"unknown reservation id: {reservation_id}")
            reserved = float(entry["reserved"])
            self.reserved_usd = max(0.0, self.reserved_usd - reserved)
            self.spent_usd += actual
            self.settled_count += 1
            self.events.append(
                {
                    "label": label or str(entry["label"]),
                    "reserved": reserved,
                    "actual": actual,
                    "spent_after": self.spent_usd,
                }
            )
            if self.spent_usd > self.limit_usd + 1e-12:
                raise BudgetExceededError(
                    f"budget hard stop after {label or entry['label']}: "
                    f"spent={self.spent_usd:.6f} limit={self.limit_usd:.2f}"
                )
            return actual

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "limit_usd": self.limit_usd,
                "spent_usd": round(self.spent_usd, 10),
                "reserved_usd": round(self.reserved_usd, 10),
                "remaining_usd": round(max(0.0, self.limit_usd - self.spent_usd - self.reserved_usd), 10),
                "settled_count": self.settled_count,
                "released_count": self.released_count,
            }


__all__ = [
    "BUCKET_EMBED",
    "BUCKET_QA",
    "BUCKET_S2",
    "BUDGET_LIMIT_USD",
    "BudgetExceededError",
    "BudgetMonitor",
    "ConcurrencyLimiter",
    "EMBEDDING_CONCURRENCY",
    "FROZEN_BUCKETS",
    "FrozenBucketSpec",
    "GENERATIVE_CONCURRENCY",
    "MAX_RETRIES",
    "RETRYABLE_STATUS_CODES",
    "TokenBucket",
    "jittered_backoff_seconds",
    "should_retry_status",
]
