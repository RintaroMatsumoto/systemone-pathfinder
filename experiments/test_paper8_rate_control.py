# -*- coding: utf-8 -*-
"""Paper 8 凍結レート制限・リトライ・予算モニタの単体テスト（API 呼び出しなし）。"""

from __future__ import annotations

import sys
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "experiments"))

from paper8_rate_control import (  # noqa: E402
    BUCKET_EMBED,
    BUCKET_QA,
    BUCKET_S2,
    BUDGET_LIMIT_USD,
    BudgetExceededError,
    BudgetMonitor,
    ConcurrencyLimiter,
    EMBEDDING_CONCURRENCY,
    FROZEN_BUCKETS,
    GENERATIVE_CONCURRENCY,
    MAX_RETRIES,
    TokenBucket,
    jittered_backoff_seconds,
    should_retry_status,
)


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += max(0.0, float(seconds))


class TestRateControl(unittest.TestCase):
    def test_frozen_constants_match_docs47(self) -> None:
        self.assertEqual(GENERATIVE_CONCURRENCY, 2)
        self.assertEqual(EMBEDDING_CONCURRENCY, 3)
        self.assertEqual(MAX_RETRIES, 6)
        self.assertEqual(BUDGET_LIMIT_USD, 2.50)
        self.assertEqual(BUCKET_QA, {"capacity": 6.0, "refill_per_sec": 1.5})
        self.assertEqual(BUCKET_S2, {"capacity": 4.0, "refill_per_sec": 1.0})
        self.assertEqual(BUCKET_EMBED, {"capacity": 6.0, "refill_per_sec": 2.0})
        self.assertEqual(
            [b.name for b in FROZEN_BUCKETS],
            ["gemini-3.5-flash-lite", "gemini-3.8-flash", "gemini-embedding-2"],
        )

    def test_token_bucket_capacity_refill_and_wait(self) -> None:
        clock = FakeClock()
        b = TokenBucket(capacity=2.0, refill_per_sec=1.0, clock=clock, sleeper=clock.sleep)
        self.assertEqual(b.acquire(), 0.0)
        self.assertEqual(b.acquire(), 0.0)
        # 3 個目は 1 秒待つ
        w = b.acquire()
        self.assertAlmostEqual(w, 1.0, places=6)
        self.assertAlmostEqual(clock.now, 1.0, places=6)
        # 10 秒進めても容量 2 を超えて溜まらない
        clock.now += 10.0
        self.assertAlmostEqual(b.available(), 2.0, places=6)

    def test_concurrency_limiter_caps_at_two(self) -> None:
        limiter = ConcurrencyLimiter(2)
        active = 0
        max_active = 0
        lock = threading.Lock()
        barrier = threading.Barrier(8)

        def worker() -> None:
            nonlocal active, max_active
            barrier.wait()
            with limiter.slot():
                with lock:
                    active += 1
                    max_active = max(max_active, active)
                time.sleep(0.005)
                with lock:
                    active -= 1

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5)
        self.assertLessEqual(max_active, 2)
        self.assertLessEqual(limiter.max_observed, 2)

    def test_backoff_bounds_determinism_and_retry_after(self) -> None:
        vals1 = [jittered_backoff_seconds("key", "gemini-3.5-flash-lite", "qa_answer", r) for r in range(1, 7)]
        vals2 = [jittered_backoff_seconds("key", "gemini-3.5-flash-lite", "qa_answer", r) for r in range(1, 7)]
        self.assertEqual(vals1, vals2)
        bases = [2.0, 4.0, 8.0, 16.0, 30.0, 30.0]
        for v, base in zip(vals1, bases):
            self.assertGreaterEqual(v, base * 0.5 - 1e-12)
            self.assertLessEqual(v, base + 1e-12)
        with self.assertRaises(ValueError):
            jittered_backoff_seconds("key", "m", "t", 0)
        with self.assertRaises(ValueError):
            jittered_backoff_seconds("key", "m", "t", 7)
        self.assertGreaterEqual(jittered_backoff_seconds("k", "m", "t", 1, retry_after_sec=45.0), 45.0)
        self.assertLessEqual(jittered_backoff_seconds("k", "m", "t", 1, retry_after_sec=999.0), 60.0)
        for code in (429, 500, 502, 503, 504):
            self.assertTrue(should_retry_status(code))
        self.assertFalse(should_retry_status(400))
        self.assertFalse(should_retry_status(401))

    def test_budget_monitor_reserve_settle_and_hard_stop(self) -> None:
        mon = BudgetMonitor(limit_usd=2.50)
        r1 = mon.reserve(1.0, "call1")
        r2 = mon.reserve(1.0, "call2")
        self.assertAlmostEqual(mon.snapshot()["reserved_usd"], 2.0)
        with self.assertRaises(BudgetExceededError):
            mon.reserve(0.51, "overflow")
        mon.settle(r1, 0.25, "call1")
        self.assertAlmostEqual(mon.snapshot()["spent_usd"], 0.25)
        mon.release(r2)
        self.assertAlmostEqual(mon.snapshot()["reserved_usd"], 0.0)
        # 上限超過前に停止し、spent+reserved+estimate > limit を許さない
        r3 = mon.reserve(2.0, "large")
        with self.assertRaises(BudgetExceededError):
            mon.reserve(0.26, "one-too-many")
        mon.settle(r3, 2.0, "large")
        self.assertAlmostEqual(mon.snapshot()["spent_usd"], 2.25)
        self.assertLessEqual(mon.snapshot()["spent_usd"] + mon.snapshot()["reserved_usd"], 2.50 + 1e-12)
        with self.assertRaises(BudgetExceededError):
            mon.reserve(0.26, "over")

    def test_budget_monitor_settle_over_limit_fails(self) -> None:
        mon = BudgetMonitor(limit_usd=1.0)
        rid = mon.reserve(0.8, "c")
        with self.assertRaises(BudgetExceededError):
            mon.settle(rid, 1.1, "c")
        self.assertAlmostEqual(mon.snapshot()["spent_usd"], 1.1)


if __name__ == "__main__":
    unittest.main()
