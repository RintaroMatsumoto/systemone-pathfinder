# -*- coding: utf-8 -*-
"""v0.3.2: providers/config のプロキシ制御・レート制御のユニットテスト（ネットワーク不要）。"""

from __future__ import annotations

import contextlib
import os
import sys
import threading
import time
import unittest
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Iterator
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from systemone_pathfinder.config import PathfinderConfig, load_config  # noqa: E402
from systemone_pathfinder.providers import GeminiDecisionClient, create_client  # noqa: E402


@contextlib.contextmanager
def clean_decider_env() -> Iterator[None]:
    """DECIDER_* と GEMINI_API_KEY を退避して削除し、終了時に完全復元する。"""
    saved = {
        key: value
        for key, value in os.environ.items()
        if key.startswith("DECIDER_") or key == "GEMINI_API_KEY"
    }
    for key in saved:
        del os.environ[key]
    try:
        yield
    finally:
        # テスト中に新たに設定された DECIDER_* も残さない
        # （urllib は *_PROXY という名前の環境変数をプロキシ設定として解釈するため）
        for key in [
            k for k in os.environ if k.startswith("DECIDER_") or k == "GEMINI_API_KEY"
        ]:
            del os.environ[key]
        os.environ.update(saved)


def _opener_proxies(opener: urllib.request.OpenerDirector) -> dict:
    """Opener に設定されているプロキシ辞書を返す（ProxyHandler が無ければ空）。"""
    for handler in opener.handlers:
        if isinstance(handler, urllib.request.ProxyHandler):
            return handler.proxies
    return {}


def _make_config(**overrides) -> PathfinderConfig:
    base = dict(
        provider="gemini",
        endpoint="https://generativelanguage.googleapis.com/v1beta",
        model="gemini-decision-1",
        api_key="dummy-key",
        timeout_sec=20.0,
        temperature=1.0,
        prob_epsilon=1e-6,
        stop_threshold=0.75,
        max_expansions=30,
        max_depth=5,
    )
    base.update(overrides)
    return PathfinderConfig(**base)


class TestLoadConfigDefaults(unittest.TestCase):
    def test_gemini_defaults(self) -> None:
        with clean_decider_env(), TemporaryDirectory() as td:
            os.environ["DECIDER_PROVIDER"] = "gemini"
            cfg = load_config(Path(td))
            self.assertEqual(cfg.min_interval_sec, 0.45)
            self.assertIsNone(cfg.bypass_proxy)

    def test_systemone_defaults(self) -> None:
        with clean_decider_env(), TemporaryDirectory() as td:
            os.environ["DECIDER_PROVIDER"] = "systemone"
            cfg = load_config(Path(td))
            self.assertEqual(cfg.min_interval_sec, 0.0)
            self.assertIsNone(cfg.bypass_proxy)

    def test_env_overrides(self) -> None:
        with clean_decider_env(), TemporaryDirectory() as td:
            os.environ["DECIDER_PROVIDER"] = "gemini"
            os.environ["DECIDER_BYPASS_PROXY"] = "true"
            os.environ["DECIDER_MIN_INTERVAL_SEC"] = "0.1"
            cfg = load_config(Path(td))
            self.assertIs(cfg.bypass_proxy, True)
            self.assertEqual(cfg.min_interval_sec, 0.1)

            os.environ["DECIDER_BYPASS_PROXY"] = "FALSE"
            cfg = load_config(Path(td))
            self.assertIs(cfg.bypass_proxy, False)

    def test_invalid_bypass_proxy_raises(self) -> None:
        with clean_decider_env(), TemporaryDirectory() as td:
            os.environ["DECIDER_PROVIDER"] = "gemini"
            os.environ["DECIDER_BYPASS_PROXY"] = "maybe"
            with self.assertRaises(ValueError):
                load_config(Path(td))

    def test_negative_min_interval_raises(self) -> None:
        with clean_decider_env(), TemporaryDirectory() as td:
            os.environ["DECIDER_PROVIDER"] = "gemini"
            os.environ["DECIDER_MIN_INTERVAL_SEC"] = "-1"
            with self.assertRaises(ValueError):
                load_config(Path(td))


class TestProxyOpener(unittest.TestCase):
    def test_bypass_true_has_empty_proxies(self) -> None:
        client = GeminiDecisionClient(api_key="dummy", bypass_proxy=True)
        self.assertEqual(_opener_proxies(client._opener), {})

    def test_bypass_false_respects_environment(self) -> None:
        client = GeminiDecisionClient(api_key="dummy", bypass_proxy=False)
        self.assertEqual(_opener_proxies(client._opener), urllib.request.getproxies())


class TestCreateClient(unittest.TestCase):
    def test_systemone_local_auto_bypass(self) -> None:
        cfg = _make_config(provider="systemone", endpoint="http://127.0.0.1:8001")
        client = create_client(cfg)
        self.assertEqual(_opener_proxies(client._opener), {})

    def test_systemone_explicit_no_bypass(self) -> None:
        cfg = _make_config(provider="systemone", endpoint="http://127.0.0.1:8001", bypass_proxy=False)
        client = create_client(cfg)
        self.assertEqual(_opener_proxies(client._opener), urllib.request.getproxies())

    def test_gemini_auto_no_bypass(self) -> None:
        cfg = _make_config(provider="gemini")
        client = create_client(cfg)
        self.assertIsInstance(client, GeminiDecisionClient)
        self.assertEqual(_opener_proxies(client._opener), urllib.request.getproxies())

    def test_gemini_explicit_bypass(self) -> None:
        cfg = _make_config(provider="gemini", bypass_proxy=True)
        client = create_client(cfg)
        self.assertEqual(_opener_proxies(client._opener), {})

    def test_gemini_min_interval_passed_through(self) -> None:
        cfg = _make_config(provider="gemini", min_interval_sec=0.2)
        client = create_client(cfg)
        self.assertEqual(client._min_interval_sec, 0.2)


class TestRateLimitThreadSafety(unittest.TestCase):
    def test_parallel_calls_are_spaced_and_first_call_does_not_sleep(self) -> None:
        interval = 0.05
        client = GeminiDecisionClient(api_key="dummy", min_interval_sec=interval)
        starts: list[float] = []
        lock = threading.Lock()

        class FakeResponse:
            def __enter__(self) -> "FakeResponse":
                return self

            def __exit__(self, *exc) -> bool:
                return False

            def read(self) -> bytes:
                return b'{"answers": {}}'

        def fake_open(req, timeout=None):
            with lock:
                starts.append(time.monotonic())
            return FakeResponse()

        client._opener = mock.Mock()
        client._opener.open.side_effect = fake_open

        t0 = time.monotonic()
        with ThreadPoolExecutor(max_workers=4) as executor:
            list(
                executor.map(
                    lambda _: client.decide("state", {"q": {"type": "noul", "instructions": "test"}}),
                    range(4),
                )
            )

        self.assertEqual(len(starts), 4)
        starts.sort()
        # 初回はスリープせず即座に開始する
        self.assertLess(starts[0] - t0, 0.03)
        # 並列でも呼び出し開始が概ね interval 以上空く
        for earlier, later in zip(starts, starts[1:]):
            self.assertGreaterEqual(later - earlier, interval * 0.8)


if __name__ == "__main__":
    unittest.main()
