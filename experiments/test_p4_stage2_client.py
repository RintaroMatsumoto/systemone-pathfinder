# -*- coding: utf-8 -*-
"""Paper 4 Stage 2: マルチモーダルクライアント拡張のオフラインテスト（モック HTTP）。"""

from __future__ import annotations

import base64
import json
import sys
import unittest
from pathlib import Path
from typing import Any, Dict, List, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from systemone_pathfinder.client import (  # noqa: E402
    ContentPart,
    MediaTokenAssertionError,
    MockDecisionClient,
    SystemOneHttpClient,
    SystemOneResponse,
    state_to_text,
)
from systemone_pathfinder.providers import GeminiDecisionClient  # noqa: E402


class _FakeResponse:
    def __init__(self, payload: Dict[str, Any], status: int = 200) -> None:
        self._body = json.dumps(payload).encode("utf-8")
        self.status = status

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> "_FakeResponse":
        return self

    def __exit__(self, *args: Any) -> None:
        return None


class _FakeOpener:
    def __init__(self, payload: Dict[str, Any]) -> None:
        self.payload = payload
        self.requests: List[Tuple[str, bytes, Dict[str, str]]] = []

    def open(self, req: Any, timeout: float = 0.0) -> _FakeResponse:
        body = req.data or b""
        self.requests.append((req.full_url, body, dict(req.header_items())))
        return _FakeResponse(self.payload)


def _opencode_client(payload: Dict[str, Any]) -> Tuple[SystemOneHttpClient, _FakeOpener]:
    client = SystemOneHttpClient(endpoint="https://example.invalid/api", model="gemini-decision-2", api_key="dummy")
    fake = _FakeOpener(payload)
    client._opener = fake  # type: ignore[assignment]
    return client, fake


def _gemini_client(payload: Dict[str, Any]) -> Tuple[GeminiDecisionClient, _FakeOpener]:
    client = GeminiDecisionClient(
        api_key="dummy",
        model="gemini-decision-2",
        endpoint="https://example.invalid/v1beta",
        min_interval_sec=0.0,
    )
    fake = _FakeOpener(payload)
    client._opener = fake  # type: ignore[assignment]
    return client, fake


QUESTIONS = {"q": {"type": "noul", "instructions": "probe"}}


class TestContentPart(unittest.TestCase):
    """ContentPart のバリデーションとヘルパ。"""

    def test_validation_and_repr(self) -> None:
        text = ContentPart.text_part("hello")
        self.assertEqual(text.kind, "text")
        img = ContentPart.image(b"1234", filename="a.png")
        self.assertIn("bytes=4", repr(img))
        with self.assertRaises(ValueError):
            ContentPart(kind="image", data=None)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            ContentPart(kind="audio", data=b"x", text="bad")
        with self.assertRaises(ValueError):
            ContentPart(kind="unknown", data=b"x")  # type: ignore[arg-type]
        self.assertEqual(state_to_text([text, img]), "hello\n[image]")


class TestOpenCodeGoClient(unittest.TestCase):
    """OpenCode Go state スキーマと画像トークン欠落検知。"""

    def test_multimodal_payload_schema(self) -> None:
        client, fake = _opencode_client({
            "answers": {"q": {"type": "noul", "noul": 0.9}},
            "usage": {"total_input_tokens": 2500, "total_output_tokens": 0},
        })
        parts = [
            ContentPart.text_part("probe text"),
            ContentPart.image(b"imgbytes", mime_type="image/png"),
            ContentPart.pdf(b"%PDF-1.4", filename="doc.pdf"),
            ContentPart.audio(b"RIFFxxxx", mime_type="audio/x-wav"),
        ]
        resp = client.decide(parts, QUESTIONS)
        self.assertIsInstance(resp, SystemOneResponse)
        self.assertEqual(resp.input_tokens, 2500)
        body = json.loads(fake.requests[0][1].decode("utf-8"))
        state = body["state"]
        self.assertIsInstance(state, list)
        self.assertEqual(state[0], "probe text")
        self.assertEqual(state[1]["type"], "image_url")
        self.assertTrue(state[1]["image_url"]["url"].startswith("data:image/png;base64,"))
        self.assertEqual(state[2]["type"], "file")
        self.assertIn("file_data", state[2]["file"])
        self.assertEqual(state[2]["file"]["filename"], "doc.pdf")
        self.assertEqual(state[3]["type"], "input_audio")
        self.assertEqual(state[3]["input_audio"]["format"], "wav")
        self.assertEqual(base64.b64decode(state[3]["input_audio"]["data"]), b"RIFFxxxx")
        headers = {k.lower(): v for k, v in fake.requests[0][2].items()}
        self.assertEqual(headers.get("user-agent"), "systemone-pathfinder/0.4.1")
        # 既存の text-only は文字列のまま
        client.decide("plain state", QUESTIONS)
        body2 = json.loads(fake.requests[1][1].decode("utf-8"))
        self.assertEqual(body2["state"], "plain state")

    def test_single_part_collapse_and_text_join(self) -> None:
        self.assertEqual(
            SystemOneHttpClient.encode_state([ContentPart.image(b"x")])["type"], "image_url"
        )
        self.assertEqual(
            SystemOneHttpClient.encode_state([ContentPart.pdf(b"%PDF")])["type"], "file"
        )
        self.assertEqual(
            SystemOneHttpClient.encode_state([ContentPart.text_part("a"), ContentPart.text_part("b")]),
            "a\nb",
        )
        self.assertEqual(
            SystemOneHttpClient.encode_state([ContentPart.text_part("t"), ContentPart.image(b"i")])[0],
            "t",
        )

    def test_image_and_pdf_token_assertion(self) -> None:
        client, _ = _opencode_client({
            "answers": {},
            "usage": {"total_input_tokens": 999, "total_output_tokens": 0},
        })
        with self.assertRaises(MediaTokenAssertionError):
            client.decide([ContentPart.text_part("t"), ContentPart.image(b"x")], QUESTIONS)
        with self.assertRaises(MediaTokenAssertionError):
            client.decide([ContentPart.text_part("t"), ContentPart.pdf(b"%PDF")], QUESTIONS)
        # text-only / audio は下限 1000 の対象外
        client.decide("just text", QUESTIONS)
        client.decide([ContentPart.audio(b"RIFF")], QUESTIONS)

    def test_audio_does_not_require_1000_tokens(self) -> None:
        client, _ = _opencode_client({
            "answers": {"q": {"type": "noul", "noul": 0.2}},
            "usage": {"total_input_tokens": 374, "total_output_tokens": 0},
        })
        resp = client.decide([ContentPart.text_part("t"), ContentPart.audio(b"RIFF")], QUESTIONS)
        self.assertEqual(resp.input_tokens, 374)


class TestGeminiDirectClient(unittest.TestCase):
    """Google Direct フラット blocks と modality 内訳検証。"""

    def test_flat_blocks_and_modality_tokens(self) -> None:
        client, fake = _gemini_client({
            "answers": {"q": {"type": "noul", "noul": 0.8}},
            "usage": {
                "total_input_tokens": 1573,
                "total_output_tokens": 0,
                "input_tokens_by_modality": [
                    {"modality": "text", "tokens": 509},
                    {"modality": "image", "tokens": 1064},
                ],
            },
        })
        parts = [
            ContentPart.text_part("probe"),
            ContentPart.image(b"img"),
            ContentPart.pdf(b"%PDF", filename="x.pdf", resolution="high"),
            ContentPart.audio(b"RIFF"),
        ]
        resp = client.decide(parts, QUESTIONS)
        body = json.loads(fake.requests[0][1].decode("utf-8"))
        blocks = body["input"]
        self.assertEqual([b["type"] for b in blocks], ["text", "image", "document", "audio"])
        self.assertEqual(blocks[1]["mime_type"], "image/png")
        self.assertEqual(blocks[2]["mime_type"], "application/pdf")
        self.assertEqual(blocks[2]["resolution"], "high")
        self.assertEqual(resp.input_tokens_by_modality, {"text": 509, "image": 1064})
        self.assertEqual(resp.input_tokens, 1573)
        # str 入力は従来の文字列 input
        client.decide("plain", QUESTIONS)
        self.assertEqual(json.loads(fake.requests[1][1].decode("utf-8"))["input"], "plain")

    def test_pdf_direct_with_image_modality_breakdown(self) -> None:
        client, _ = _gemini_client({
            "answers": {},
            "usage": {
                "total_input_tokens": 1700,
                "total_output_tokens": 0,
                "input_tokens_by_modality": {"text": 620, "image": 1080},
            },
        })
        resp = client.decide([ContentPart.text_part("t"), ContentPart.pdf(b"%PDF")], QUESTIONS)
        self.assertEqual(resp.input_tokens, 1700)
        self.assertEqual(resp.input_tokens_by_modality["image"], 1080)

    def test_image_token_assertion_total_and_modality(self) -> None:
        client, _ = _gemini_client({
            "answers": {},
            "usage": {"total_input_tokens": 300, "total_output_tokens": 0},
        })
        with self.assertRaises(MediaTokenAssertionError):
            client.decide([ContentPart.text_part("t"), ContentPart.image(b"x")], QUESTIONS)

        client2, _ = _gemini_client({
            "answers": {},
            "usage": {
                "total_input_tokens": 1573,
                "total_output_tokens": 0,
                "input_tokens_by_modality": {"text": 1573},
            },
        })
        with self.assertRaises(MediaTokenAssertionError):
            client2.decide([ContentPart.text_part("t"), ContentPart.image(b"x")], QUESTIONS)

        # text-only は低トークンでも可
        client.decide("text", QUESTIONS)


class TestMockBackwardCompatibility(unittest.TestCase):
    """Mock クライアントの str / Sequence 両対応。"""

    def test_mock_accepts_parts(self) -> None:
        mock = MockDecisionClient()
        r1 = mock.decide("hello", {"q": {"type": "noul", "instructions": "hello world"}})
        r2 = mock.decide(
            [ContentPart.text_part("hello"), ContentPart.image(b"img")],
            {"q": {"type": "noul", "instructions": "hello world"}},
        )
        self.assertIn("q", r1.answers)
        self.assertIn("q", r2.answers)
        self.assertEqual(mock.call_count, 2)

    def test_response_default_modality_dict_independent(self) -> None:
        r1 = SystemOneResponse(answers={}, latency_ms=1.0)
        r2 = SystemOneResponse(answers={}, latency_ms=1.0)
        self.assertEqual(r1.input_tokens_by_modality, {})
        self.assertIsNot(r1.input_tokens_by_modality, r2.input_tokens_by_modality)


class TestExistingBehaviorUnchanged(unittest.TestCase):
    """既存テキスト挙動の互換確認。"""

    def test_mock_default_choice_and_noul(self) -> None:
        mock = MockDecisionClient()
        resp = mock.decide(
            "apple banana",
            {
                "c": {"type": "choice", "criteria": {"fruit": "apple", "veg": "carrot"}},
                "n": {"type": "noul", "instructions": "apple banana"},
            },
        )
        self.assertEqual(resp.answers["c"]["choice"], "fruit")
        self.assertGreaterEqual(resp.answers["n"]["probability"], 0.0)


if __name__ == "__main__":
    unittest.main()
