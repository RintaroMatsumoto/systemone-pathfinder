# -*- coding: utf-8 -*-
"""Paper 4 Stage 0 パイロットハーネスのオフラインユニットテスト（ネットワーク不要）。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from exp_p4_stage0_pilot import (  # noqa: E402
    IMAGE_QUESTIONS,
    ContentPart,
    _extract_json_object,
    aggregate_rows,
    encode_google_input,
    encode_opencode_state,
    encode_vertex_parts,
    score_item,
)


class TestPayloadEncoders(unittest.TestCase):
    """マルチモーダル payload エンコーダの形式テスト。"""

    def test_opencode_image_part_uses_image_url_data_url(self) -> None:
        parts = [
            ContentPart(kind="text", text="probe"),
            ContentPart(kind="image", data=b"\x89PNG\r\n", mime="image/png", filename="a.png"),
        ]
        state = encode_opencode_state(parts)
        self.assertIsInstance(state, list)
        self.assertEqual(state[0], "probe")
        self.assertEqual(state[1]["type"], "image_url")
        self.assertTrue(state[1]["image_url"]["url"].startswith("data:image/png;base64,"))

    def test_opencode_pdf_and_audio_formats(self) -> None:
        pdf_parts = [ContentPart(kind="pdf", data=b"%PDF", mime="application/pdf", filename="x.pdf")]
        pdf_state = encode_opencode_state(pdf_parts)
        self.assertEqual(pdf_state["type"], "file")
        self.assertIn("file_data", pdf_state["file"])
        self.assertEqual(pdf_state["file"]["filename"], "x.pdf")

        audio_state = encode_opencode_state([ContentPart(kind="audio", data=b"RIFF", mime="audio/wav")])
        self.assertEqual(audio_state["type"], "input_audio")
        self.assertEqual(audio_state["input_audio"]["format"], "wav")
        self.assertNotIn("data:", audio_state["input_audio"]["data"])

    def test_google_input_flat_blocks(self) -> None:
        parts = [
            ContentPart(kind="text", text="probe"),
            ContentPart(kind="image", data=b"img", mime="image/png"),
            ContentPart(kind="pdf", data=b"pdf", mime="application/pdf"),
            ContentPart(kind="audio", data=b"wav", mime="audio/wav"),
        ]
        inp = encode_google_input(parts)
        self.assertIsInstance(inp, list)
        self.assertEqual([b["type"] for b in inp], ["text", "image", "document", "audio"])
        self.assertEqual(inp[1]["mime_type"], "image/png")
        self.assertEqual(inp[2]["mime_type"], "application/pdf")
        self.assertEqual(encode_google_input([ContentPart(kind="text", text="only text")]), "only text")

    def test_vertex_inline_data(self) -> None:
        parts = encode_vertex_parts([ContentPart(kind="image", data=b"img", mime="image/png")])
        self.assertEqual(len(parts), 1)
        self.assertIn("inlineData", parts[0])
        self.assertEqual(parts[0]["inlineData"]["mimeType"], "image/png")


class TestScoringHelpers(unittest.TestCase):
    """回答スコアリング・集計・JSON パースのテスト。"""

    def test_score_and_aggregate_noul_and_choice(self) -> None:
        item = {
            "id": "x",
            "category": "normal",
            "language": "ja",
            "labels": {
                "is_confidential": False,
                "is_old_version": False,
                "is_review_document": True,
                "amount_consistent": True,
                "has_approval_stamp": True,
                "document_type": "application",
            },
        }
        answers = {
            "is_confidential": {"type": "noul", "noul": 0.02, "confidence": 0.98},
            "is_old_version": {"type": "noul", "noul": 0.01, "confidence": 0.99},
            "is_review_document": {"type": "noul", "noul": 0.97, "confidence": 0.97},
            "amount_consistent": {"type": "noul", "noul": 0.95, "confidence": 0.95},
            "has_approval_stamp": {"type": "noul", "noul": 0.96, "confidence": 0.96},
            "document_type": {
                "type": "choice",
                "choice": "application",
                "probabilities": {"application": 0.95, "receipt": 0.03, "other": 0.02},
                "confidence": 0.95,
            },
        }
        rows = score_item(item, IMAGE_QUESTIONS, answers)
        self.assertEqual(len(rows), 6)
        metrics = aggregate_rows(rows)
        self.assertEqual(metrics["n_noul"], 5)
        self.assertEqual(metrics["n_choice"], 1)
        self.assertEqual(metrics["overall_accuracy"], 1.0)
        self.assertIsNotNone(metrics["noul_ece"])
        self.assertIsNotNone(metrics["noul_brier"])
        self.assertIsNotNone(metrics["choice_multiclass_brier"])

    def test_aggregate_empty_rows(self) -> None:
        metrics = aggregate_rows([])
        self.assertIsNone(metrics["overall_accuracy"])
        self.assertIsNone(metrics["noul_ece"])

    def test_extract_json_and_bool(self) -> None:
        obj = _extract_json_object('```json\n{"q01": true, "q02": false}\n```')
        self.assertEqual(obj, {"q01": True, "q02": False})
        self.assertEqual(_extract_json_object('prefix {"a": 1} suffix'), {"a": 1})
        self.assertEqual(_extract_json_object("not json"), {})


if __name__ == "__main__":
    unittest.main()
