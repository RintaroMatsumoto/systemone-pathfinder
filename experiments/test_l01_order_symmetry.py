# -*- coding: utf-8 -*-
"""L-01（順序バイアス検証）のユニットテスト（ネットワーク不要・モック完結）。"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from exp_l01_order_symmetry import (  # noqa: E402
    _pearson,
    _spearman,
    main,
    make_clusters,
    make_biased_mock_scorer,
    measure_cluster,
    probe_pair,
    run_experiment,
)
from systemone_pathfinder.client import MockDecisionClient  # noqa: E402


class TestL01OrderSymmetry(unittest.TestCase):
    """L-01 の設計・指標・モック実験を検証する。"""

    def test_make_clusters_deterministic_and_ordered(self) -> None:
        a = make_clusters(3, 4, seed=7)
        b = make_clusters(3, 4, seed=7)
        self.assertEqual([[i.item_id for i in c] for c in a], [[i.item_id for i in c] for c in b])
        for cluster in a:
            versions = [int(it.item_id.rsplit("_v", 1)[1]) for it in cluster]
            self.assertEqual(versions, sorted(versions))  # v1 が最古、末尾が最新

    def test_probe_pair_asks_both_directions(self) -> None:
        items = make_clusters(1, 2)[0]
        seen = []
        base = make_biased_mock_scorer(position_bias=0.0)

        def recording(state: str, q_spec: dict) -> dict:
            seen.append(str(q_spec.get("instructions", "")))
            return base(state, q_spec)

        client = MockDecisionClient(scorer=recording)
        p_ab = probe_pair(client, items[0], items[1])
        p_ba = probe_pair(client, items[1], items[0])
        self.assertEqual(len(seen), 2)
        self.assertIn(f"A '{items[0].title}'", seen[0])
        self.assertIn(f"A '{items[1].title}'", seen[1])
        self.assertTrue(0.0 < p_ab < 1.0 and 0.0 < p_ba < 1.0)

    def test_no_bias_has_near_zero_symmetry_error(self) -> None:
        items = make_clusters(1, 4)[0]
        client = MockDecisionClient(scorer=make_biased_mock_scorer(position_bias=0.0))
        row = measure_cluster(client, items)
        self.assertLess(row["mean_symmetry_error"], 0.01)

    def test_position_bias_creates_curl_and_error(self) -> None:
        items = make_clusters(1, 5)[0]
        client = MockDecisionClient(scorer=make_biased_mock_scorer(position_bias=0.25))
        row = measure_cluster(client, items)
        self.assertGreater(row["mean_symmetry_error"], 0.05)
        self.assertGreater(row["curl_ratio_raw"], 0.0)
        self.assertEqual(len(row["pairs"]), 10)  # 5 choose 2

    def test_symmetric_eval_recovers_accuracy(self) -> None:
        items = make_clusters(1, 6)[0]
        client = MockDecisionClient(scorer=make_biased_mock_scorer(position_bias=0.3))
        row = measure_cluster(client, items)
        self.assertGreaterEqual(row["tau_symmetric"], row["tau_raw"])

    def test_correlation_helpers(self) -> None:
        self.assertAlmostEqual(_pearson([1, 2, 3], [2, 4, 6]), 1.0)
        self.assertAlmostEqual(_pearson([1, 2, 3], [6, 4, 2]), -1.0)
        self.assertAlmostEqual(_spearman([1, 2, 3], [10, 20, 30]), 1.0)
        self.assertIsNone(_pearson([1, 1, 1], [2, 4, 6]))

    def test_run_experiment_schema(self) -> None:
        client = MockDecisionClient(scorer=make_biased_mock_scorer())
        res = run_experiment(client, n_clusters=2, items_per_cluster=4)
        for key in ("clusters", "correlations", "summary", "experiment", "seed"):
            self.assertIn(key, res)
        self.assertEqual(len(res["clusters"]), 2)
        self.assertIn("curl_vs_symmetry_error_spearman", res["correlations"])

    def test_dry_run_does_not_write(self) -> None:
        with TemporaryDirectory() as td:
            out = Path(td) / "should_not_exist.json"
            rc = main(["--dry-run", "--clusters", "2", "--items-per-cluster", "3", "--out", str(out)])
            self.assertEqual(rc, 0)
            self.assertFalse(out.exists())

    def test_full_run_writes_json(self) -> None:
        with TemporaryDirectory() as td:
            out = Path(td) / "result.json"
            rc = main(["--clusters", "2", "--items-per-cluster", "3", "--out", str(out)])
            self.assertEqual(rc, 0)
            payload = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(payload["provider"], "mock")
            self.assertEqual(len(payload["clusters"]), 2)


if __name__ == "__main__":
    unittest.main()
