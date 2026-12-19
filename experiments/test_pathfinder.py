"""systemone_pathfinder の単体テストおよび数理的恒等式・回帰テスト。"""

from __future__ import annotations

import math
import random
import sys
import unittest
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from systemone_pathfinder.akinator import AkinatorSearcher, Hypothesis
from systemone_pathfinder.binary_bayes import ProbabilisticBinarySearch
from systemone_pathfinder.calibration import (
    apply_binary_temperature_scaling,
    apply_temperature_scaling,
    clip_prob,
    compute_brier_score,
    compute_ece,
    prob_to_cost,
)
from systemone_pathfinder.client import MockDecisionClient
from systemone_pathfinder.heuristics import keyword_overlap_heuristic
from systemone_pathfinder.sprt import SPRTMonitor, SPRTStatus
from systemone_pathfinder.stats import (
    bootstrap_ci,
    clopper_pearson_ci,
    mcnemar_exact_test,
    wilcoxon_signed_rank_test,
)
from systemone_pathfinder.tree_search import AstSummaryTreeAdapter, Pathfinder, TreeNode


class InMemoryTreeAdapter:
    """バックトラック・多段探索・DAG を検証するためのインメモリ木/グラフアダプタ。"""

    def __init__(self, nodes: Dict[str, TreeNode], edges: Dict[str, List[str]], contents: Dict[str, str]) -> None:
        self._nodes = nodes
        self._edges = edges
        self._contents = contents

    def get_node(self, node_id: str) -> TreeNode:
        return self._nodes[node_id]

    def get_children(self, node_id: str) -> List[TreeNode]:
        return [self._nodes[cid] for cid in self._edges.get(node_id, [])]

    def read_leaf_content(self, node_id: str, max_chars: int = 3000) -> str:
        return self._contents.get(node_id, "")[:max_chars]


class TestCalibrationAndMathIdentities(unittest.TestCase):
    """校正関数・温度スケーリングの分配関数恒等式・ECE/Brier のテスト。"""

    def test_clip_and_cost(self) -> None:
        self.assertAlmostEqual(clip_prob(0.0, 1e-5), 1e-5)
        self.assertAlmostEqual(clip_prob(1.0, 1e-5), 1.0 - 1e-5)
        self.assertGreater(prob_to_cost(0.0, 1e-5), 0.0)
        self.assertAlmostEqual(prob_to_cost(0.5), -math.log(0.5))

    def test_temperature_scaling_partition_identity_and_rank_reversal(self) -> None:
        """系 1c 修正版: g_T(pi) = (1/T) g(pi) + sum log Z_T(u) と不均一分岐での順位逆転を検証。"""
        p_root = {"A": 0.5, "B": 0.5}
        p_a = {"a1": 0.80, "a2": 0.20}
        p_b = {"b1": 0.82, **{f"b{i}": 0.02 for i in range(2, 11)}}
        temp = 2.0

        r_t = apply_temperature_scaling(p_root, temp)
        a_t = apply_temperature_scaling(p_a, temp)
        b_t = apply_temperature_scaling(p_b, temp)

        g1_a1 = prob_to_cost(p_root["A"]) + prob_to_cost(p_a["a1"])
        g1_b1 = prob_to_cost(p_root["B"]) + prob_to_cost(p_b["b1"])
        g2_a1 = prob_to_cost(r_t["A"]) + prob_to_cost(a_t["a1"])
        g2_b1 = prob_to_cost(r_t["B"]) + prob_to_cost(b_t["b1"])

        # 正確な恒等式: g_T = (1/T) g_1 + log Z_T(root) + log Z_T(parent)
        z_root = sum(v ** (1.0 / temp) for v in p_root.values())
        z_a = sum(v ** (1.0 / temp) for v in p_a.values())
        z_b = sum(v ** (1.0 / temp) for v in p_b.values())
        self.assertAlmostEqual(g2_a1, g1_a1 / temp + math.log(z_root) + math.log(z_a), places=6)
        self.assertAlmostEqual(g2_b1, g1_b1 / temp + math.log(z_root) + math.log(z_b), places=6)

        # 不均一分岐により同一深度でも順位が逆転することを確認
        self.assertLess(g1_b1, g1_a1)
        self.assertLess(g2_a1, g2_b1)

    def test_binary_temperature_scaling(self) -> None:
        p = 0.9
        p_flat = apply_binary_temperature_scaling(p, temperature=2.0)
        self.assertLess(p_flat, p)
        self.assertGreater(p_flat, 0.5)
        self.assertAlmostEqual(apply_binary_temperature_scaling(0.5, temperature=3.0), 0.5, places=6)

    def test_ece_and_brier(self) -> None:
        probs = [0.1, 0.1, 0.9, 0.9]
        labels = [0, 0, 1, 1]
        ece, _ = compute_ece(probs, labels, num_bins=5)
        brier = compute_brier_score(probs, labels)
        self.assertAlmostEqual(ece, 0.1, places=6)
        self.assertAlmostEqual(brier, 0.01, places=6)


class TestPathfinder(unittest.TestCase):
    """階層木探索のバックトラック・尺度統一・葉ヒューリスティック・SPRT 統合・DAG 緩和を検証。"""

    def test_backtrack_to_true_leaf_normalized_mode(self) -> None:
        nodes = {
            "root": TreeNode("root", "root", "root", False),
            "decoy_dir": TreeNode("decoy_dir", "decoy_dir", "decoy", False),
            "true_dir": TreeNode("true_dir", "true_dir", "true", False),
            "decoy_leaf": TreeNode("decoy_leaf", "decoy_leaf", "decoy leaf", True),
            "true_leaf": TreeNode("true_leaf", "true_leaf", "true leaf", True),
        }
        edges = {
            "root": ["decoy_dir", "true_dir"],
            "decoy_dir": ["decoy_leaf"],
            "true_dir": ["true_leaf"],
        }
        contents = {
            "decoy_leaf": "unrelated content",
            "true_leaf": "strands-decider-e2b latency 0.17s",
        }
        adapter = InMemoryTreeAdapter(nodes, edges, contents)

        def custom_scorer(state: str, q_spec: Dict[str, Any]) -> Dict[str, Any]:
            if q_spec["type"] == "choice":
                if "Current Node: root" in state:
                    return {"choice": "c_0", "probabilities": {"c_0": 0.8, "c_1": 0.2}}
            if q_spec["type"] == "noul":
                if "latency 0.17s" in state:
                    return {"noul": 0.95}
                return {"noul": 0.10}
            return {}

        client = MockDecisionClient(scorer=custom_scorer)
        finder = Pathfinder(client=client, adapter=adapter, stop_threshold=0.75, scoring_mode="normalized")
        res = finder.search("strands-decider-e2b", "root", top_k=1)

        self.assertEqual(len(res.targets), 1)
        self.assertEqual(res.targets[0].node.node_id, "true_leaf")
        # 単独子ノードでは遷移確率 1.0 のため、cum_prob は root->true_dir の 0.2 と一致
        self.assertAlmostEqual(res.targets[0].cumulative_prob, 0.2, places=4)

    def test_normalized_mode_scale_consistency_across_batch_boundary(self) -> None:
        """C-6 回帰テスト: B=12 (choice) と B=13 (noulグローバル正規化) で確率和=1が統一される。"""
        nodes: Dict[str, TreeNode] = {
            "root": TreeNode("root", "root", "root", False),
            "dir12": TreeNode("dir12", "dir12", "dir12", False),
            "dir13": TreeNode("dir13", "dir13", "dir13", False),
        }
        edges: Dict[str, List[str]] = {"root": ["dir12", "dir13"], "dir12": [], "dir13": []}
        contents: Dict[str, str] = {}
        for i in range(12):
            nid = f"a_{i}"
            nodes[nid] = TreeNode(nid, nid, f"item {nid}", True)
            edges["dir12"].append(nid)
            contents[nid] = "irrelevant"
        for i in range(13):
            nid = f"b_{i}"
            nodes[nid] = TreeNode(nid, nid, f"item {nid}", True)
            edges["dir13"].append(nid)
            contents[nid] = "irrelevant"

        adapter = InMemoryTreeAdapter(nodes, edges, contents)

        def scorer(state: str, q_spec: Dict[str, Any]) -> Dict[str, Any]:
            if q_spec["type"] == "choice":
                crit = q_spec["criteria"]
                if len(crit) == 2:
                    return {"probabilities": {"c_0": 0.5, "c_1": 0.5}}
                # dir12: 3件が等しく有望、残り9件は無関係
                probs = {f"c_{i}": (0.30 if i < 3 else 0.10 / 9.0) for i in range(len(crit))}
                return {"probabilities": probs}
            if q_spec["type"] == "noul":
                inst = q_spec.get("instructions", "")
                if any(f"(b_{i})" in inst for i in range(3)):
                    return {"noul": 0.90}
                return {"noul": 0.01}
            return {}

        finder = Pathfinder(client=MockDecisionClient(scorer=scorer), adapter=adapter, scoring_mode="normalized")
        p12, _, _ = finder._score_children("q", nodes["dir12"], adapter.get_children("dir12"))
        p13, _, _ = finder._score_children("q", nodes["dir13"], adapter.get_children("dir13"))

        self.assertAlmostEqual(sum(p12.values()), 1.0, places=6)
        self.assertAlmostEqual(sum(p13.values()), 1.0, places=6)
        # 両フォルダで3件が有望なとき、ともに各 ~0.30-0.32 となり 10倍の尺度乖離が起きない
        self.assertAlmostEqual(p12["a_0"], 0.30, delta=0.02)
        self.assertAlmostEqual(p13["b_0"], 0.32, delta=0.03)

    def test_leaf_heuristic_is_strictly_zero(self) -> None:
        """M-2 回帰テスト: ゴール候補となる葉ノードで h(leaf) = 0.0。"""
        leaf = TreeNode("f1", "unrelated.py", "unrelated summary", is_leaf=True)
        internal = TreeNode("d1", "unrelated_dir", "unrelated dir", is_leaf=False)
        self.assertEqual(keyword_overlap_heuristic("quantum warp", leaf, weight=0.6), 0.0)
        self.assertGreater(keyword_overlap_heuristic("quantum warp", internal, weight=0.6), 0.0)

    def test_sprt_integrated_early_stopping(self) -> None:
        """C-2 回帰テスト: Pathfinder に統合された Beta SPRT が負例を早期打ち切りする。"""
        nodes = {"root": TreeNode("root", "root", "root", False)}
        edges: Dict[str, List[str]] = {"root": []}
        contents: Dict[str, str] = {}
        for i in range(10):
            nid = f"leaf_{i}"
            nodes[nid] = TreeNode(nid, nid, f"doc {i}", True)
            edges["root"].append(nid)
            contents[nid] = "completely unrelated document"

        adapter = InMemoryTreeAdapter(nodes, edges, contents)

        def neg_scorer(state: str, q_spec: Dict[str, Any]) -> Dict[str, Any]:
            if q_spec["type"] == "choice":
                crit = q_spec["criteria"]
                return {"probabilities": {k: 1.0 / len(crit) for k in crit}}
            return {"noul": 0.02}

        sprt = SPRTMonitor(theta0=0.20, theta1=0.75, alpha=0.05, beta=0.10, mode="beta_density")
        finder = Pathfinder(
            client=MockDecisionClient(scorer=neg_scorer),
            adapter=adapter,
            stop_threshold=0.75,
            sprt_monitor=sprt,
        )
        res = finder.search("non-existent topic", "root", top_k=1)
        self.assertTrue(res.stopped_by_sprt)
        self.assertEqual(len(res.targets), 0)
        self.assertLess(res.leaf_checks, 5)

    def test_graph_relaxation_finds_shorter_path_in_dag(self) -> None:
        """DAG で後から発見されるより低コストな経路で g_cost が正しく更新される。"""
        nodes = {
            "root": TreeNode("root", "root", "root", False),
            "mid": TreeNode("mid", "mid", "mid", False),
            "goal": TreeNode("goal", "goal", "goal", True),
        }
        edges = {"root": ["mid", "goal"], "mid": ["goal"]}
        contents = {"goal": "answer"}
        adapter = InMemoryTreeAdapter(nodes, edges, contents)

        def scorer(state: str, q_spec: Dict[str, Any]) -> Dict[str, Any]:
            if q_spec["type"] == "choice":
                # root -> mid (0.9) -> goal (1.0) は合計確率 0.9、root -> goal は 0.1
                return {"probabilities": {"c_0": 0.9, "c_1": 0.1}}
            return {"noul": 0.95}

        finder = Pathfinder(client=MockDecisionClient(scorer=scorer), adapter=adapter, stop_threshold=0.75)
        res = finder.search("q", "root", top_k=1)
        self.assertEqual(len(res.targets), 1)
        self.assertEqual(res.targets[0].path, ("root", "mid", "goal"))


class TestSPRTAndBinaryBayesAndAkinator(unittest.TestCase):
    """Beta SPRT・Burnashev-Zigangirov 二分探索・Akinator・統計検定の検証。"""

    def test_sprt_accept_h1_and_accept_h0(self) -> None:
        """C-2 回帰テスト: H0 採択が ACCEPT_H0 であり、Beta 密度比の尤度比恒等式が成り立つ。"""
        sprt = SPRTMonitor(theta0=0.2, theta1=0.7, alpha=0.05, beta=0.10, mode="beta_density", concentration=4.0)
        status = SPRTStatus.CONTINUE
        for _ in range(5):
            status = sprt.update(0.9)
            if status != SPRTStatus.CONTINUE:
                break
        self.assertEqual(status, SPRTStatus.ACCEPT_H1)

        sprt.reset()
        for _ in range(5):
            status = sprt.update(0.05)
            if status != SPRTStatus.CONTINUE:
                break
        self.assertEqual(status, SPRTStatus.ACCEPT_H0)

        # 数値モンテカルロ検証: H0 (Beta(a0, b0)) のもとで E[exp(dLLR)] == 1.0
        rng = random.Random(12345)
        a0, b0 = 0.2 * 4.0, 0.8 * 4.0
        n_mc = 20000
        avg_lr = sum(math.exp(sprt.delta_llr(rng.betavariate(a0, b0))) for _ in range(n_mc)) / n_mc
        self.assertAlmostEqual(avg_lr, 1.0, delta=0.05)
        self.assertLess(sprt.expected_delta_llr("H0"), 0.0)
        self.assertGreater(sprt.expected_delta_llr("H1"), 0.0)
        self.assertGreater(sprt.wald_expected_steps("H0"), 0.0)

    def test_binary_bayes_no_duplicate_pivot_and_no_false_convergence(self) -> None:
        """C-4 回帰テスト: 同一ピボット重複問い合わせ禁止＆曖昧モデルで偽収束しないこと。"""
        items = [f"item_{i}" for i in range(32)]

        def ambiguous_scorer(state: str, q_spec: Dict[str, Any]) -> Dict[str, Any]:
            if q_spec["type"] == "noul":
                return {"noul": 0.40}
            return {"probabilities": {"before": 0.50, "after": 0.50}}

        pbs = ProbabilisticBinarySearch(
            MockDecisionClient(scorer=ambiguous_scorer),
            stop_confidence=0.80,
            direct_hit_threshold=0.80,
            max_steps=10,
        )
        res = pbs.search("ambiguous", items)
        visited_pivots = [s.pivot_index for s in res.trace]
        # すべての評価ピボットが一意（重複ゼロ）
        self.assertEqual(len(visited_pivots), len(set(visited_pivots)))
        # 完全に無情報な観測では偽収束して 0.80 に達しない
        self.assertLess(res.confidence, 0.50)

    def test_binary_bayes_recovers_from_noise_and_scales_to_n1000(self) -> None:
        """C-4 回帰テスト: 初期誤判定から回復し、かつ N=1000 の直接一致で即座に高確信確定する。"""
        items = [f"day_{i}" for i in range(16)]
        target_idx = 11
        calls = 0

        def noisy_scorer(state: str, q_spec: Dict[str, Any]) -> Dict[str, Any]:
            nonlocal calls
            pos_line = [ln for ln in state.splitlines() if ln.startswith("Ordered Sequence Position:")][0]
            cur = int(pos_line.split(":")[1].strip().split()[0]) - 1
            if q_spec["type"] == "noul":
                return {"noul": 0.92 if cur == target_idx else 0.03}
            calls += 1
            if calls == 1:
                # 初回だけ逆方向を返してノイズ耐性を検証
                return {"probabilities": {"before": 0.85, "after": 0.15}}
            if cur < target_idx:
                return {"probabilities": {"before": 0.05, "after": 0.95}}
            return {"probabilities": {"before": 0.95, "after": 0.05}}

        pbs = ProbabilisticBinarySearch(MockDecisionClient(scorer=noisy_scorer), max_steps=12)
        res = pbs.search("find day_11", items)
        self.assertEqual(res.best_index, target_idx)
        self.assertEqual(len([s.pivot_index for s in res.trace]), len({s.pivot_index for s in res.trace}))

        # N=1000 の中央で即ヒットしたとき、測度次元バグで 0.012 に押し潰されないこと
        big_items = [f"v_{i}" for i in range(1000)]

        def immediate_hit_scorer(state: str, q_spec: Dict[str, Any]) -> Dict[str, Any]:
            if q_spec["type"] == "noul":
                return {"noul": 0.95}
            return {"probabilities": {"before": 0.5, "after": 0.5}}

        res_big = ProbabilisticBinarySearch(MockDecisionClient(scorer=immediate_hit_scorer)).search("q", big_items)
        self.assertTrue(res_big.stopped_by_direct_hit)
        self.assertEqual(res_big.steps, 1)
        self.assertGreaterEqual(res_big.confidence, 0.90)

    def test_binary_bayes_transition_mode_git_bisect(self) -> None:
        """transition モード: 単調状態列の初回変化点 i* を O(log N)・重複ピボット 0 で厳密特定する。"""
        n = 64
        true_change = 41
        items = [f"v0.{i + 1}.0: {'ASYNC_180MS' if i >= true_change else 'LEGACY_1800MS'}" for i in range(n)]

        def transition_scorer(state: str, q_spec: Dict[str, Any]) -> Dict[str, Any]:
            return {"noul": 0.95 if "ASYNC_180MS" in state else 0.05}

        pbs = ProbabilisticBinarySearch(
            MockDecisionClient(scorer=transition_scorer),
            error_floor=0.08,
            stop_confidence=0.80,
            max_steps=16,
            mode="transition",
        )
        res = pbs.search("Async latency drop to 180ms", items)
        pivots = [s.pivot_index for s in res.trace]
        self.assertEqual(res.best_index, true_change)
        self.assertEqual(len(pivots), len(set(pivots)))
        self.assertLessEqual(res.steps, 8)

    def test_akinator_identifies_target(self) -> None:
        hyps = [
            Hypothesis("A", "Uses GPU and CUDA"),
            Hypothesis("B", "Uses CPU only and SQLite"),
        ]
        qs = ["Does it use GPU?"]

        def scorer(state: str, q_spec: Dict[str, Any]) -> Dict[str, Any]:
            return {"noul": 0.95 if "Uses GPU" in state else 0.05}

        akinator = AkinatorSearcher(MockDecisionClient(scorer=scorer), stop_confidence=0.8)
        res = akinator.run(hyps, qs, oracle_fn=lambda q: True)
        self.assertEqual(res.identified_id, "A")
        self.assertTrue(res.converged)
        self.assertGreater(res.confidence, 0.8)

    def test_stats_helpers(self) -> None:
        mc = mcnemar_exact_test([True, True, True, True, False, False], [True, False, False, False, False, False])
        self.assertEqual(mc["a_only"], 3.0)
        self.assertEqual(mc["b_only"], 0.0)
        self.assertAlmostEqual(mc["p_value"], 0.25, places=6)

        lo, hi = clopper_pearson_ci(4, 6)
        self.assertAlmostEqual(lo, 0.223, delta=0.005)
        self.assertAlmostEqual(hi, 0.957, delta=0.005)

        wx = wilcoxon_signed_rank_test([10.0, 12.0, 14.0, 16.0, 18.0, 20.0], [1.0, 2.0, 3.0, 4.0, 5.0, 6.0])
        self.assertLess(wx["p_value"], 0.05)

        b_lo, b_hi = bootstrap_ci([1.0, 2.0, 3.0, 4.0, 5.0])
        self.assertLessEqual(b_lo, 3.0)
        self.assertGreaterEqual(b_hi, 3.0)


class TestProvidersCliAndMcp(unittest.TestCase):
    """3 プロバイダ・AstSummaryTreeAdapter・CLI (`sys1-find`)・MCP JSON-RPC サーバーの統合テスト。"""

    def test_provider_factory_three_providers(self) -> None:
        from systemone_pathfinder.client import SystemOneHttpClient
        from systemone_pathfinder.config import PathfinderConfig
        from systemone_pathfinder.providers import GeminiDecisionClient, create_client

        for prov, cls, key in (
            ("mock", MockDecisionClient, ""),
            ("systemone", SystemOneHttpClient, ""),
            ("gemini", GeminiDecisionClient, "dummy-key"),
        ):
            cfg = PathfinderConfig(
                provider=prov,  # type: ignore[arg-type]
                endpoint="http://127.0.0.1:8001",
                model="test-model",
                api_key=key,
                timeout_sec=5.0,
                temperature=1.0,
                prob_epsilon=1e-6,
                stop_threshold=0.75,
                max_expansions=10,
                max_depth=3,
            )
            self.assertIsInstance(create_client(cfg), cls)

    def test_ast_summary_tree_adapter(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            pkg = root / "mypkg"
            pkg.mkdir()
            (pkg / "__init__.py").write_text('"""Sample package docstring."""\n', encoding="utf-8")
            good_py = pkg / "worker.py"
            good_py.write_text(
                '"""Worker module for async jobs.\n\nMore details.\n"""\n\n'
                "class JobRunner:\n    pass\n\n"
                "def run_once():\n    return 1\n\n"
                "async def run_async():\n    return 2\n",
                encoding="utf-8",
            )
            bad_py = pkg / "broken.py"
            bad_py.write_text("# Fallback head line\ndef broken(:\n    pass\n", encoding="utf-8")

            adapter = AstSummaryTreeAdapter(root)
            good_node = adapter.get_node(str(good_py))
            self.assertTrue(good_node.is_leaf)
            self.assertIn("Worker module for async jobs.", good_node.summary)
            self.assertIn("[symbols: JobRunner, run_once, run_async]", good_node.summary)

            bad_node = adapter.get_node(str(bad_py))
            self.assertTrue(bad_node.is_leaf)
            self.assertIn("Fallback head line", bad_node.summary)

            pkg_node = adapter.get_node(str(pkg))
            self.assertFalse(pkg_node.is_leaf)
            self.assertIn("Sample package docstring.", pkg_node.summary)

    def test_mcp_jsonrpc_initialize_list_and_call(self) -> None:
        import json
        from systemone_pathfinder.config import PathfinderConfig
        from systemone_pathfinder.mcp_server import handle_jsonrpc_message

        cfg = PathfinderConfig(
            provider="mock",
            endpoint="",
            model="mock",
            api_key="",
            timeout_sec=5.0,
            temperature=1.0,
            prob_epsilon=1e-6,
            stop_threshold=0.75,
            max_expansions=5,
            max_depth=3,
        )

        init_resp = handle_jsonrpc_message({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}, cfg)
        assert init_resp is not None
        self.assertIn("protocolVersion", init_resp["result"])

        list_resp = handle_jsonrpc_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}, cfg)
        assert list_resp is not None
        tool_names = [t["name"] for t in list_resp["result"]["tools"]]
        self.assertEqual(
            tool_names,
            [
                "search_tree",
                "bisect_history",
                "health_check",
                "sort_documents",
                "triage_files",
                "undo_triage",
                "apply_triage_moves",
                "curate_for_rag",
                "suggest_criterion_questions",
            ],
        )

        call_resp = handle_jsonrpc_message(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "health_check", "arguments": {}},
            },
            cfg,
        )
        assert call_resp is not None
        payload = json.loads(call_resp["result"]["content"][0]["text"])
        self.assertTrue(payload["healthy"])
        self.assertEqual(payload["provider"], "mock")

    def test_mcp_stdio_subprocess_e2e(self) -> None:
        import json
        import subprocess
        import sys

        requests = "\n".join(
            [
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
                json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}),
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 3,
                        "method": "tools/call",
                        "params": {"name": "health_check", "arguments": {}},
                    }
                ),
            ]
        ) + "\n"
        proc = subprocess.run(
            [sys.executable, "-m", "systemone_pathfinder.cli", "mcp", "--provider", "mock"],
            input=requests,
            encoding="utf-8",
            capture_output=True,
            timeout=15,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
        self.assertEqual(len(lines), 3)
        r1, r2, r3 = (json.loads(ln) for ln in lines)
        self.assertEqual(r1["id"], 1)
        self.assertIn("protocolVersion", r1["result"])
        self.assertEqual(r2["id"], 2)
        self.assertEqual(
            [t["name"] for t in r2["result"]["tools"]],
            [
                "search_tree",
                "bisect_history",
                "health_check",
                "sort_documents",
                "triage_files",
                "undo_triage",
                "apply_triage_moves",
                "curate_for_rag",
                "suggest_criterion_questions",
            ],
        )
        self.assertEqual(r3["id"], 3)
        health_payload = json.loads(r3["result"]["content"][0]["text"])
        self.assertTrue(health_payload["healthy"])
        self.assertEqual(health_payload["provider"], "mock")

    def test_cli_health_tree_and_bisect(self) -> None:
        import io
        import json
        from contextlib import redirect_stdout
        from systemone_pathfinder.cli import main as cli_main

        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli_main(["health", "--provider", "mock", "--json"])
        self.assertEqual(rc, 0)
        self.assertTrue(json.loads(buf.getvalue())["healthy"])

        buf = io.StringIO()
        repo_root = Path(__file__).resolve().parent.parent
        with redirect_stdout(buf):
            rc = cli_main(
                ["bisect", "--provider", "mock", "--file", str(repo_root / "README.md"), "--query", "SPRT", "--json"]
            )
        self.assertEqual(rc, 0)
        out = json.loads(buf.getvalue())
        self.assertGreaterEqual(out["total_items"], 1)


if __name__ == "__main__":
    unittest.main()
