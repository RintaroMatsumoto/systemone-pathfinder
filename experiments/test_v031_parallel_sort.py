# -*- coding: utf-8 -*-
"""Issue #6: parallel sorting must match the sequential result and respect max_api_calls."""
from __future__ import annotations

import re
import unittest

from systemone_pathfinder.client import MockDecisionClient
from systemone_pathfinder.decision_sort import DecisionSorter, SortItem


def _items(n: int = 12) -> list[SortItem]:
    return [
        SortItem(
            item_id=f"doc{i:02d}",
            title=f"doc{i:02d}",
            preview_text=f"メモ {i} の概要。",
            full_text=f"メモ {i} の概要。" + ("詳細な本文。" * (i % 3 + 1)),
        )
        for i in range(1, n + 1)
    ]


def _scorer(state: str, q_spec: dict) -> dict:
    instructions = str(q_spec.get("instructions", ""))
    m = re.search(r"A '([^']+)'.*B '([^']+)'", instructions)
    if not m:
        return {"probability": 0.5}
    m1 = re.search(r"\d+", m.group(1))
    m2 = re.search(r"\d+", m.group(2))
    assert m1 is not None and m2 is not None
    na = int(m1.group())
    nb = int(m2.group())
    return {"probability": 0.9 if na < nb else 0.1}


class TestV031ParallelSort(unittest.TestCase):
    """Issue #6: スレッドセーフ並列ソートの自動検証。"""

    def test_parallel_matches_sequential(self) -> None:
        seq = DecisionSorter(client=MockDecisionClient(scorer=_scorer), max_api_calls=400, max_workers=1)
        par = DecisionSorter(client=MockDecisionClient(scorer=_scorer), max_api_calls=400, max_workers=4)
        items = _items()
        plan_seq = seq.sort(items, criterion="番号の小さい順")
        plan_par = par.sort(items, criterion="番号の小さい順")
        self.assertEqual(plan_par.ordered_ids, plan_seq.ordered_ids)
        self.assertAlmostEqual(plan_par.curl_ratio, plan_seq.curl_ratio, places=9)

    def test_parallel_respects_max_api_calls(self) -> None:
        sorter = DecisionSorter(client=MockDecisionClient(scorer=_scorer), max_api_calls=5, max_workers=4)
        plan = sorter.sort(_items(), criterion="番号の小さい順")
        self.assertLessEqual(plan.api_calls, 5)

    def test_max_workers_is_clamped(self) -> None:
        self.assertEqual(DecisionSorter(client=MockDecisionClient(), max_workers=99)._max_workers, 4)
        self.assertEqual(DecisionSorter(client=MockDecisionClient(), max_workers=0)._max_workers, 1)


if __name__ == "__main__":
    unittest.main()
