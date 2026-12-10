# -*- coding: utf-8 -*-
"""Issue #4: usage (input/output tokens) must be parsed and shown honestly."""
import json

from systemone_pathfinder.client import SystemOneHttpClient
from systemone_pathfinder.decision_sort import SortItem, SortPlan
from systemone_pathfinder.ux_ops import format_sort_plan_friendly

ANSWERS = {"q": {"choice": "a", "confidence": 0.9}}


class _FakeResponse:
    def __init__(self, body: bytes) -> None:
        self._body = body

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> "_FakeResponse":
        return self

    def __exit__(self, *exc: object) -> bool:
        return False


class _FakeOpener:
    def __init__(self, body: bytes) -> None:
        self._body = body

    def open(self, req: object, timeout: float | None = None) -> _FakeResponse:
        return _FakeResponse(self._body)


def _client_with(payload: dict) -> SystemOneHttpClient:
    client = SystemOneHttpClient(endpoint="http://127.0.0.1:9", model="m", timeout_sec=1.0)
    client._opener = _FakeOpener(json.dumps(payload).encode("utf-8"))  # type: ignore[attr-defined]
    return client


def test_usage_input_output_tokens() -> None:
    client = _client_with({"answers": ANSWERS, "usage": {"input_tokens": 120, "output_tokens": 7}})
    resp = client.decide("state", {"q": {"type": "choice"}})
    assert (resp.input_tokens, resp.output_tokens) == (120, 7)


def test_usage_prompt_completion_aliases() -> None:
    client = _client_with({"answers": ANSWERS, "usage": {"prompt_tokens": 33, "completion_tokens": 5}})
    resp = client.decide("state", {"q": {"type": "choice"}})
    assert (resp.input_tokens, resp.output_tokens) == (33, 5)


def test_usage_total_aliases_take_precedence() -> None:
    client = _client_with({"answers": ANSWERS, "usage": {
        "total_input_tokens": 11, "input_tokens": 1,
        "total_output_tokens": 4, "output_tokens": 2,
    }})
    resp = client.decide("state", {"q": {"type": "choice"}})
    assert (resp.input_tokens, resp.output_tokens) == (11, 4)


def test_usage_missing_falls_back_to_zero() -> None:
    client = _client_with({"answers": ANSWERS})
    resp = client.decide("state", {"q": {"type": "choice"}})
    assert (resp.input_tokens, resp.output_tokens) == (0, 0)


def _plan(input_tokens: int, output_tokens: int) -> SortPlan:
    return SortPlan(
        ordered_ids=["a.txt", "b.txt"],
        scores={"a.txt": 1.0, "b.txt": 0.0},
        curl_ratio=0.0,
        ambiguous_pairs=[],
        api_calls=2,
        rtt_rounds=2,
        stage2_escalations=0,
        total_latency_ms=12.0,
        total_input_tokens=input_tokens,
        total_output_tokens=output_tokens,
    )


def _items() -> list[SortItem]:
    return [
        SortItem(item_id="a.txt", title="memo_a", preview_text="", full_text=""),
        SortItem(item_id="b.txt", title="memo_b", preview_text="", full_text=""),
    ]


def test_friendly_display_hides_zero_input_tokens() -> None:
    text = format_sort_plan_friendly(_plan(0, 0), _items())
    assert "usage 未提供" in text
    assert "入力 0" not in text


def test_friendly_display_shows_usage_when_present() -> None:
    text = format_sort_plan_friendly(_plan(120, 7), _items())
    assert "入力 120 / 出力 7 トークン" in text
