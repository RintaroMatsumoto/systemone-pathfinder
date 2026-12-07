"""仮説 H1〜H4 およびベイズ二分探索 O(log N) 収束の制御合成ベンチマーク（Step 1）。

docs/06_formal_verification_plan.md の修正版命題 1〜4 から導かれる予測仮説を、
パラメータ (d, B, rho, bias) を厳密に制御した合成木上で検証し、理論と実装の完全整合を確認する。
外部依存ゼロ・固定シードにより誰でも 100% 再現可能。
"""

from __future__ import annotations

import json
import math
import random
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from systemone_pathfinder.binary_bayes import ProbabilisticBinarySearch
from systemone_pathfinder.calibration import apply_temperature_scaling, clip_prob
from systemone_pathfinder.client import DecisionClient, SystemOneResponse
from systemone_pathfinder.sprt import SPRTMonitor, SPRTStatus
from systemone_pathfinder.stats import clopper_pearson_ci, mcnemar_exact_test, wilcoxon_signed_rank_test
from systemone_pathfinder.tree_search import Pathfinder, TreeNode


class SyntheticTreeAdapter:
    """深さ d・分岐数 B の完全 B 分木をオンデマンド生成する合成アダプタ。

    ノード ID 規約:
        ルートは "r"、子ノードは "<parent>/<child_idx>"。
        正解葉は指定パス target_path（例: (0, 2, 1, ...)）で与えられる。
    """

    def __init__(self, depth: int, branching: int, target_path: Tuple[int, ...]) -> None:
        self.depth = depth
        self.branching = branching
        self.target_path = target_path
        self.ancestor_ids = {"r"}
        cur = "r"
        for idx in target_path:
            cur = f"{cur}/{idx}"
            self.ancestor_ids.add(cur)
        self.target_leaf_id = cur

    def _node_depth(self, node_id: str) -> int:
        return 0 if node_id == "r" else node_id.count("/")

    def get_node(self, node_id: str) -> TreeNode:
        d = self._node_depth(node_id)
        is_leaf = d >= self.depth
        return TreeNode(
            node_id=node_id,
            label=node_id,
            summary=f"Node {node_id}",
            is_leaf=is_leaf,
        )

    def get_children(self, node_id: str) -> List[TreeNode]:
        d = self._node_depth(node_id)
        if d >= self.depth:
            return []
        return [
            TreeNode(
                node_id=f"{node_id}/{i}",
                label=f"{node_id}/{i}",
                summary=f"Node {node_id}/{i}",
                is_leaf=(d + 1 >= self.depth),
            )
            for i in range(self.branching)
        ]

    def read_leaf_content(self, node_id: str, max_chars: int = 3000) -> str:
        return f"LEAF_ID={node_id}"


class ControlledSyntheticClient:
    """(noise_rate rho, asymmetric_bias, batch_choice_bug) を制御できる合成 System 1 クライアント。"""

    def __init__(
        self,
        adapter: SyntheticTreeAdapter,
        rng: random.Random,
        signal_prob: float = 0.80,
        noise_rate: float = 0.0,
        asymmetric_false_boost: float = 0.0,
        simulate_local_choice_split: bool = False,
        choice_batch_size: int = 10,
    ) -> None:
        self._adapter = adapter
        self._rng = rng
        self._signal = signal_prob
        self._rho = noise_rate
        self._asym_boost = asymmetric_false_boost
        self._local_split = simulate_local_choice_split
        self._split_size = choice_batch_size
        # 静的観測モデル: 同一ノード・同一クエリには常に同じ確率を返す（キャッシュ）
        self._node_scores: Dict[str, float] = {}

    def _raw_score(self, node_id: str) -> float:
        if node_id in self._node_scores:
            return self._node_scores[node_id]
        is_true = node_id in self._adapter.ancestor_ids
        # 情報欠落率 rho: 確率 rho で観測ラベルが完全に不透明（一様ノイズ）になる
        if self._rng.random() < self._rho:
            score = self._rng.betavariate(2.0, 2.0) * 0.5 + 0.1
        elif is_true:
            score = clip_prob(self._rng.gauss(self._signal, 0.08), 0.02)
        else:
            # 非対称過信バイアスがある場合、誤りノードの一部が過大評価される
            base = 0.08 + self._asym_boost * (1.0 if self._rng.random() < 0.35 else 0.0)
            score = clip_prob(self._rng.gauss(base, 0.06), 0.01)
        self._node_scores[node_id] = score
        return score

    def decide(self, state: str, questions: Dict[str, Dict[str, Any]]) -> SystemOneResponse:
        answers: Dict[str, Dict[str, Any]] = {}
        for q_id, q_spec in questions.items():
            q_type = q_spec.get("type")
            if q_type == "choice":
                criteria: Dict[str, str] = q_spec.get("criteria", {})
                raw: Dict[str, float] = {}
                for k, desc in criteria.items():
                    nid = desc.replace("Node ", "").strip()
                    raw[k] = self._raw_score(nid)
                total = sum(raw.values()) or 1.0
                probs = {k: v / total for k, v in raw.items()}
                best = max(probs, key=probs.get)
                answers[q_id] = {"choice": best, "confidence": probs[best], "probabilities": probs}
            elif q_type == "noul":
                if "is_sufficient" == q_id:
                    leaf_id = ""
                    for line in state.splitlines():
                        if line.startswith("LEAF_ID="):
                            leaf_id = line.split("=", 1)[1].strip()
                            break
                    is_target = leaf_id == self._adapter.target_leaf_id
                    p = 0.92 if is_target else 0.05
                    answers[q_id] = {"noul": p}
                else:
                    # instructions に "(<node_id>)" が含まれる
                    inst = str(q_spec.get("instructions", ""))
                    start = inst.find("(")
                    end = inst.find(")", start + 1)
                    nid = inst[start + 1 : end] if start != -1 and end != -1 else ""
                    answers[q_id] = {"noul": self._raw_score(nid)}
        return SystemOneResponse(answers=answers, latency_ms=0.1)


def verify_h1_calibration_depth(trials: int = 50, seed: int = 101) -> Dict[str, Any]:
    """H1: 深さ d in {2, 4, 6, 8} における較正モデル vs 非対称過信モデルの Recall@1 推移。"""
    rng = random.Random(seed)
    branching = 4
    results: Dict[str, Any] = {}
    for depth in (2, 4, 6, 8):
        cal_hits: List[bool] = []
        bias_hits: List[bool] = []
        for _ in range(trials):
            target = tuple(rng.randrange(branching) for _ in range(depth))
            adapter = SyntheticTreeAdapter(depth=depth, branching=branching, target_path=target)

            # 1) 較正済みモデル（非対称過信なし）
            c_cal = ControlledSyntheticClient(adapter, random.Random(rng.randrange(10**9)), signal_prob=0.82, asymmetric_false_boost=0.0)
            f_cal = Pathfinder(c_cal, adapter, max_expansions=depth * 3, max_depth=depth, stop_threshold=0.75)
            r_cal = f_cal.search("q", "r", top_k=1)
            cal_hits.append(bool(r_cal.targets and r_cal.targets[0].node.node_id == adapter.target_leaf_id))

            # 2) 非対称過信モデル（誤り枝の一部が過大評価され E[delta' - delta*] > 0）
            c_bias = ControlledSyntheticClient(adapter, random.Random(rng.randrange(10**9)), signal_prob=0.82, asymmetric_false_boost=0.65)
            f_bias = Pathfinder(c_bias, adapter, max_expansions=depth * 3, max_depth=depth, stop_threshold=0.75)
            r_bias = f_bias.search("q", "r", top_k=1)
            bias_hits.append(bool(r_bias.targets and r_bias.targets[0].node.node_id == adapter.target_leaf_id))

        k_cal = sum(cal_hits)
        k_bias = sum(bias_hits)
        results[f"d={depth}"] = {
            "calibrated_r1": round(k_cal / trials, 3),
            "calibrated_ci95": [round(x, 3) for x in clopper_pearson_ci(k_cal, trials)],
            "asymmetric_bias_r1": round(k_bias / trials, 3),
            "asymmetric_bias_ci95": [round(x, 3) for x in clopper_pearson_ci(k_bias, trials)],
            "mcnemar_p": round(mcnemar_exact_test(cal_hits, bias_hits)["p_value"], 5),
        }
    return results


def verify_h2_batch_normalization(trials: int = 80, seed: int = 202) -> Dict[str, Any]:
    """H2: 分岐数 B in {8, 16, 32, 64} でローカル choice 分割 vs グローバル正規化 noul を比較。"""
    rng = random.Random(seed)
    batch_m = 10
    results: Dict[str, Any] = {}
    for branching in (8, 20, 32, 64):
        local_choice_hits: List[bool] = []
        global_noul_hits: List[bool] = []
        for _ in range(trials):
            # 正解は1つ、競合する準関連候補が1つ同居し、他はすべて低スコア (eps ~ 0.02)
            target_idx = rng.randrange(branching)
            raw_scores = [clip_prob(rng.gauss(0.02, 0.015), 0.005) for _ in range(branching)]
            raw_scores[target_idx] = clip_prob(rng.gauss(0.80, 0.08), 0.1)
            # 正解と同じバッチに 1 つ準関連（0.55）を配置すると、ローカル正規化で正解の確率が
            # 0.80/(0.80+0.55+...) ~ 0.55 に低下する一方、無関係バッチの 1位が ~0.3-0.6 に浮上する
            batch_start = (target_idx // batch_m) * batch_m
            co_idx = batch_start + ((target_idx - batch_start + 1) % min(batch_m, branching - batch_start))
            if co_idx != target_idx:
                raw_scores[co_idx] = clip_prob(rng.gauss(0.75, 0.08), 0.1)

            # 手法 A: バッチ分割ローカル choice（各バッチ和=1）
            local_probs = [0.0] * branching
            for s in range(0, branching, batch_m):
                seg = raw_scores[s : s + batch_m]
                seg_sum = sum(seg) or 1.0
                for off, v in enumerate(seg):
                    local_probs[s + off] = v / seg_sum
            local_top = max(range(branching), key=lambda i: local_probs[i])
            local_choice_hits.append(local_top == target_idx)

            # 手法 B: 並列 noul 収集後のグローバル正規化（修正版 Pathfinder の normalized モード）
            global_probs = apply_temperature_scaling({str(i): v for i, v in enumerate(raw_scores)}, temperature=1.0)
            global_top = int(max(global_probs, key=global_probs.get))
            global_noul_hits.append(global_top == target_idx)

        k_loc = sum(local_choice_hits)
        k_glb = sum(global_noul_hits)
        results[f"B={branching}"] = {
            "local_choice_split_r1": round(k_loc / trials, 3),
            "global_noul_norm_r1": round(k_glb / trials, 3),
            "mcnemar_p": round(mcnemar_exact_test(global_noul_hits, local_choice_hits)["p_value"], 6),
        }
    return results


def verify_h3_observability_phase_transition(trials: int = 50, seed: int = 303) -> Dict[str, Any]:
    """H3: 情報欠落率 rho in {0.0, 0.2, 0.4, 0.6, 0.8} に対する展開数と Recall@1 の相転移。"""
    rng = random.Random(seed)
    depth = 4
    branching = 4  # |L| = 256 葉
    results: Dict[str, Any] = {}
    exp_by_rho: Dict[float, List[float]] = {}
    for rho in (0.0, 0.2, 0.4, 0.6, 0.8):
        hits = 0
        exps: List[float] = []
        leaf_checks: List[float] = []
        for _ in range(trials):
            target = tuple(rng.randrange(branching) for _ in range(depth))
            adapter = SyntheticTreeAdapter(depth=depth, branching=branching, target_path=target)
            client = ControlledSyntheticClient(adapter, random.Random(rng.randrange(10**9)), signal_prob=0.85, noise_rate=rho)
            finder = Pathfinder(client, adapter, max_expansions=120, max_depth=depth, stop_threshold=0.75)
            res = finder.search("q", "r", top_k=1)
            if res.targets and res.targets[0].node.node_id == adapter.target_leaf_id:
                hits += 1
            exps.append(float(res.expansions))
            leaf_checks.append(float(res.leaf_checks))
        exp_by_rho[rho] = exps
        results[f"rho={rho:.1f}"] = {
            "recall_at_1": round(hits / trials, 3),
            "avg_expansions": round(sum(exps) / trials, 2),
            "avg_leaf_checks": round(sum(leaf_checks) / trials, 2),
        }
    wx = wilcoxon_signed_rank_test(exp_by_rho[0.8], exp_by_rho[0.0])
    results["wilcoxon_exp_rho08_vs_rho00_p"] = round(wx["p_value"], 6)
    return results


def verify_h4_beta_sprt_wald(trials: int = 500, seed: int = 404) -> Dict[str, Any]:
    """H4: Beta 密度比 SPRT の実測停止ステップ数 vs Wald 理論値、および誤り率 (alpha, beta) 検証。"""
    rng = random.Random(seed)
    alpha, beta = 0.05, 0.10
    configs = {
        "moderate_separation_low_overshoot": (0.35, 0.55, 4.0),
        "high_separation_with_overshoot": (0.20, 0.75, 4.0),
    }
    out: Dict[str, Any] = {}
    for label, (theta0, theta1, kappa) in configs.items():
        a0, b0 = theta0 * kappa, (1.0 - theta0) * kappa
        a1, b1 = theta1 * kappa, (1.0 - theta1) * kappa
        monitor = SPRTMonitor(
            theta0=theta0,
            theta1=theta1,
            alpha=alpha,
            beta=beta,
            mode="beta_density",
            concentration=kappa,
        )

        h0_steps: List[int] = []
        h0_false_accept_h1 = 0
        for _ in range(trials):
            monitor.reset()
            for step in range(1, 500):
                st = monitor.update(rng.betavariate(a0, b0))
                if st != SPRTStatus.CONTINUE:
                    h0_steps.append(step)
                    if st == SPRTStatus.ACCEPT_H1:
                        h0_false_accept_h1 += 1
                    break

        h1_steps: List[int] = []
        h1_false_accept_h0 = 0
        for _ in range(trials):
            monitor.reset()
            for step in range(1, 500):
                st = monitor.update(rng.betavariate(a1, b1))
                if st != SPRTStatus.CONTINUE:
                    h1_steps.append(step)
                    if st == SPRTStatus.ACCEPT_H0:
                        h1_false_accept_h0 += 1
                    break

        out[label] = {
            "theta0": theta0,
            "theta1": theta1,
            "concentration": kappa,
            "trials_per_hypothesis": trials,
            "target_alpha": alpha,
            "empirical_type1_rate": round(h0_false_accept_h1 / trials, 4),
            "target_beta": beta,
            "empirical_type2_rate": round(h1_false_accept_h0 / trials, 4),
            "wald_pred_E_N_H0": round(monitor.wald_expected_steps("H0"), 2),
            "empirical_E_N_H0": round(sum(h0_steps) / len(h0_steps), 2),
            "wald_pred_E_N_H1": round(monitor.wald_expected_steps("H1"), 2),
            "empirical_E_N_H1": round(sum(h1_steps) / len(h1_steps), 2),
        }
    return out


def verify_h5_binary_bayes_log_n(trials: int = 40, seed: int = 505) -> Dict[str, Any]:
    """H5: 修正版 Burnashev-Zigangirov ベイズ二分探索の N in {32, 128, 512, 1024} での O(log N) 検証。"""
    rng = random.Random(seed)
    noise_flip_prob = 0.10
    results: Dict[str, Any] = {}
    for n in (32, 128, 512, 1024):
        items = [f"ver_{i}" for i in range(n)]
        exact_hits = 0
        steps_list: List[int] = []
        dup_violations = 0
        for _ in range(trials):
            target = rng.randrange(n)
            local_rng = random.Random(rng.randrange(10**9))

            class _Oracle:
                def decide(self, state: str, questions: Dict[str, Dict[str, Any]]) -> SystemOneResponse:
                    pos_line = [ln for ln in state.splitlines() if ln.startswith("Ordered Sequence Position:")][0]
                    cur = int(pos_line.split(":")[1].strip().split()[0]) - 1
                    is_flip = local_rng.random() < noise_flip_prob
                    if cur == target:
                        p_here = 0.15 if is_flip else 0.90
                        p_b, p_a = 0.5, 0.5
                    elif cur < target:
                        p_here = 0.04
                        p_b, p_a = (0.85, 0.15) if is_flip else (0.10, 0.90)
                    else:
                        p_here = 0.04
                        p_b, p_a = (0.15, 0.85) if is_flip else (0.90, 0.10)
                    return SystemOneResponse(
                        answers={
                            "is_here": {"noul": p_here},
                            "direction": {"probabilities": {"before": p_b, "after": p_a}},
                        },
                        latency_ms=0.1,
                    )

            pbs = ProbabilisticBinarySearch(_Oracle(), error_floor=0.10, stop_confidence=0.80, max_steps=30)
            res = pbs.search("find change", items)
            pivots = [s.pivot_index for s in res.trace]
            if len(pivots) != len(set(pivots)):
                dup_violations += 1
            if res.best_index == target:
                exact_hits += 1
            steps_list.append(res.steps)

        results[f"N={n}"] = {
            "log2_N": round(math.log2(n), 2),
            "avg_steps": round(sum(steps_list) / trials, 2),
            "exact_match_rate": round(exact_hits / trials, 3),
            "duplicate_pivot_violations": dup_violations,
        }
    return results


def main() -> None:
    report = {
        "H1_depth_and_asymmetric_bias": verify_h1_calibration_depth(),
        "H2_cross_batch_normalization": verify_h2_batch_normalization(),
        "H3_observability_phase_transition": verify_h3_observability_phase_transition(),
        "H4_beta_sprt_wald_consistency": verify_h4_beta_sprt_wald(),
        "H5_binary_bayes_O_log_N": verify_h5_binary_bayes_log_n(),
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    out_path = Path(__file__).resolve().parent / "synthetic_verification_results.json"
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nSaved to {out_path}")


if __name__ == "__main__":
    main()
