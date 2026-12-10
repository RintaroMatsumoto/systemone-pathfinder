# -*- coding: utf-8 -*-
"""Issue #8: wizard answers must be matched by pair_id, not by exact question text."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from systemone_pathfinder.client import MockDecisionClient
from systemone_pathfinder.config import PathfinderConfig
from systemone_pathfinder.criterion_elicitor import CriterionElicitor
from systemone_pathfinder.decision_sort import SortItem
from systemone_pathfinder.mcp_server import handle_jsonrpc_message


def _items() -> list[SortItem]:
    texts = ["初版のメモ。", "調査のメモ。", "応用のメモ。", "最新の改訂版。"]
    return [
        SortItem(item_id=f"doc{i}.txt", title=f"doc{i}", preview_text=t, full_text=t)
        for i, t in enumerate(texts)
    ]


def _cfg() -> PathfinderConfig:
    return PathfinderConfig(
        provider="mock",
        endpoint="",
        model="mock",
        api_key="",
        timeout_sec=5.0,
        temperature=1.0,
        prob_epsilon=1e-6,
        stop_threshold=0.75,
        max_expansions=10,
        max_depth=4,
    )


def _call(cfg: PathfinderConfig, arguments: dict) -> dict:
    resp = handle_jsonrpc_message(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "suggest_criterion_questions", "arguments": arguments},
        },
        cfg,
    )
    assert resp is not None
    return json.loads(resp["result"]["content"][0]["text"])


class TestV031WizardPairId(unittest.TestCase):
    """Issue #8: pair_id 優先照合と既回答ペア再提示防止の自動検証。"""

    def test_pair_id_is_stable_and_matches_questions(self) -> None:
        elicitor = CriterionElicitor(client=MockDecisionClient())
        first = elicitor.generate_sort_question_entries(_items(), max_pairs=8)
        second = elicitor.generate_sort_question_entries(_items(), max_pairs=8)
        self.assertEqual([e["pair_id"] for e in first], [e["pair_id"] for e in second])
        self.assertEqual([e["question"] for e in first], elicitor.generate_sort_questions(_items(), max_pairs=8))
        self.assertEqual(len({e["pair_id"] for e in first}), len(first))

    def test_mcp_accepts_answer_by_pair_id_with_altered_question_text(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for i, text in enumerate(["初版のメモ。", "調査のメモ。", "応用のメモ。", "最新の改訂版。"]):
                (root / f"doc{i}.txt").write_text(text, encoding="utf-8")
            cfg = _cfg()
            first = _call(cfg, {"directory": str(root)})
            self.assertEqual(first["status"], "ask_user")
            question, pair_id = first["next_question"], first["next_pair_id"]
            self.assertTrue(pair_id)
            second = _call(
                cfg,
                {
                    "directory": str(root),
                    "answers": [{"pair_id": pair_id, "question": "completely different text", "answer_yes": True}],
                },
            )
            if second["status"] == "ask_user":
                self.assertNotEqual(second["next_question"], question)
                self.assertNotEqual(second.get("next_pair_id"), pair_id)

    def test_mcp_accepts_answer_by_question_text_for_backward_compatibility(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for i, text in enumerate(["初版のメモ。", "調査のメモ。", "応用のメモ。", "最新の改訂版。"]):
                (root / f"doc{i}.txt").write_text(text, encoding="utf-8")
            cfg = _cfg()
            first = _call(cfg, {"directory": str(root)})
            self.assertEqual(first["status"], "ask_user")
            second = _call(
                cfg,
                {"directory": str(root), "answers": [{"question": first["next_question"], "answer_yes": False}]},
            )
            self.assertIn(second["status"], ("ask_user", "identified"))


if __name__ == "__main__":
    unittest.main()
