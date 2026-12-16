# -*- coding: utf-8 -*-
"""memoryagentbench_harness の回帰テスト（ネットワーク・parquet 不要）。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from memory_baselines import RuleDecisionClient  # noqa: E402
from memoryagentbench_harness import (  # noqa: E402
    evaluate_row,
    find_evidence_ids,
    parse_facts,
    row_to_entries,
    subject_key,
)


def _row() -> dict:
    """小さな合成条件（3 事実・1 質問）。"""
    context = (
        "Here is a list of facts:\n"
        "0. goaltender is associated with the sport of ice hockey.\n"
        "1. pesäpallo was created in the country of Finland.\n"
        "2. goaltender is associated with the sport of pesäpallo.\n"
    )
    return {
        "context": context,
        "questions": ["Which sport is goaltender associated with?"],
        "answers": [["pesäpallo"]],
        "metadata": {"source": "synthetic_test"},
    }


class MemoryAgentBenchHarnessTest(unittest.TestCase):
    """前処理・根拠特定・キュレーション結線の回帰テスト。"""

    def test_parse_facts_drops_header_and_numbering(self) -> None:
        self.assertEqual(
            parse_facts(_row()["context"]),
            [
                "goaltender is associated with the sport of ice hockey.",
                "pesäpallo was created in the country of Finland.",
                "goaltender is associated with the sport of pesäpallo.",
            ],
        )

    def test_subject_key_groups_revisions(self) -> None:
        self.assertEqual(
            subject_key("goaltender is associated with the sport of ice hockey."), "goaltender"
        )
        self.assertEqual(
            subject_key("goaltender is associated with the sport of pesäpallo."), "goaltender"
        )
        self.assertEqual(
            subject_key("pesäpallo was created in the country of Finland."), "pesäpallo"
        )

    def test_row_to_entries_preserves_arrival_order(self) -> None:
        entries = row_to_entries(_row())
        self.assertEqual([e.id for e in entries], ["fact_00000", "fact_00001", "fact_00002"])
        self.assertEqual(entries[2].topic, "goaltender")

    def test_find_evidence_ids_returns_matches_in_order(self) -> None:
        entries = row_to_entries(_row())
        self.assertEqual(find_evidence_ids(entries, ["pesäpallo"]), ["fact_00001", "fact_00002"])

    def test_evaluate_row_keeps_latest_revision(self) -> None:
        out = evaluate_row(RuleDecisionClient(), _row(), provider="rule")
        summary = out["summary"]
        self.assertEqual(summary["source"], "synthetic_test")
        self.assertEqual(summary["latest_evidence_kept_rate"], 1.0)
        self.assertGreater(summary["reduction_ratio"], 0.0)
        self.assertTrue(summary["kept_ids"])

    def test_evaluate_row_no_curation_keeps_everything(self) -> None:
        out = evaluate_row(RuleDecisionClient(), _row(), provider="none")
        summary = out["summary"]
        self.assertEqual(summary["reduction_ratio"], 0.0)
        self.assertEqual(len(summary["kept_ids"]), 3)


if __name__ == "__main__":
    unittest.main()
