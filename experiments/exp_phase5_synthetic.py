"""Phase 5 制御合成検証スクリプト（API コスト $0・固定シード seed=42）。

検証対象:
- Exp S0:
  - H_S1: 逐次二分挿入 vs Multi-Pivot (K=7) vs スパースランダムグラフ+HodgeRank
  - H_S2: 循環雑音 gamma in {0.0, 0.1, 0.2, 0.4} における CurlRatio と (1 - tau) の相関
- Exp F0:
  - H_F1: 単層 normalized vs 二層 Open-Set 仕訳（ID 70件 + OOD 30件, 32葉フォルダ）
  - H_F2: 匿名化フォルダ木（dir_001 等）における FolderView A vs FolderView B
- Exp A0:
  - ランダムペア選択 vs AkinatorSearcher（M in {4, 8, 16}, 尤度ノイズ 10%, 各40試行）
"""

from __future__ import annotations

import json
import math
import random
import re
from pathlib import Path
from typing import Any, Dict, List, Sequence, Tuple

from systemone_pathfinder.akinator import AkinatorSearcher, Hypothesis
from systemone_pathfinder.client import MockDecisionClient
from systemone_pathfinder.decision_filing import DecisionFiler, FolderTreeAdapter, FolderView
from systemone_pathfinder.decision_sort import (
    DecisionSorter,
    PairwiseEdge,
    SortItem,
    hodge_rank,
    kendall_tau,
)
from systemone_pathfinder.stats import (
    bootstrap_ci,
    clopper_pearson_ci,
    mcnemar_exact_test,
    wilcoxon_signed_rank_test,
)

RESULTS_PATH = Path(__file__).resolve().parent / "phase5_synthetic_results.json"


def _pearson_corr(xs: Sequence[float], ys: Sequence[float]) -> float:
    n = len(xs)
    if n < 2:
        return 0.0
    mx = sum(xs) / n
    my = sum(ys) / n
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    den_x = math.sqrt(sum((x - mx) ** 2 for x in xs))
    den_y = math.sqrt(sum((y - my) ** 2 for y in ys))
    if den_x <= 1e-12 or den_y <= 1e-12:
        return 0.0
    return num / (den_x * den_y)


def _spearman_corr_values(xs: Sequence[float], ys: Sequence[float]) -> float:
    def _ranks(vals: Sequence[float]) -> List[float]:
        indexed = sorted(enumerate(vals), key=lambda t: t[1])
        ranks = [0.0] * len(vals)
        i = 0
        while i < len(indexed):
            j = i
            while j + 1 < len(indexed) and math.isclose(indexed[j + 1][1], indexed[i][1], abs_tol=1e-12):
                j += 1
            avg_r = 0.5 * (i + j) + 1.0
            for k in range(i, j + 1):
                ranks[indexed[k][0]] = avg_r
            i = j + 1
        return ranks

    return _pearson_corr(_ranks(xs), _ranks(ys))


# ---------------------------------------------------------------------------
# Exp S0: H_S1 (Parallel RTT & Accuracy) + H_S2 (CurlRatio Detection)
# ---------------------------------------------------------------------------


def run_exp_s0(seed: int = 42) -> Dict[str, Any]:
    """Exp S0 (H_S1, H_S2) を実行する。"""
    rng = random.Random(seed)
    n_values = [20, 50, 100]
    etas = [0.0, 0.1, 0.2]
    trials = 30

    h_s1_conditions: List[Dict[str, Any]] = []
    all_rtt_bin: List[float] = []
    all_rtt_mp: List[float] = []
    all_tau_bin: List[float] = []
    all_tau_mp: List[float] = []
    all_tau_sp: List[float] = []

    for n in n_values:
        for eta in etas:
            taus_bin: List[float] = []
            taus_mp: List[float] = []
            taus_sp: List[float] = []
            rtts_bin: List[float] = []
            rtts_mp: List[float] = []
            rtts_sp: List[float] = []

            for trial_idx in range(trials):
                true_ids = [f"doc_{i:03d}" for i in range(n)]
                shuffled = list(true_ids)
                rng.shuffle(shuffled)
                items = [
                    SortItem(
                        item_id=doc_id,
                        title=f"Item {int(doc_id.split('_')[1])}",
                        preview_text=f"content for {doc_id}",
                        full_text=f"full content for {doc_id}",
                    )
                    for doc_id in shuffled
                ]

                # 試行ごとに固定ノイズ表を作成し、3手法を同一ノイズ条件で比較
                pair_probs: Dict[Tuple[int, int], float] = {}
                for i in range(n):
                    for j in range(i + 1, n):
                        p_base = rng.uniform(0.82, 0.96)
                        if rng.random() < eta:
                            p_base = 1.0 - p_base
                        pair_probs[(i, j)] = p_base
                        pair_probs[(j, i)] = 1.0 - p_base

                def scorer(state: str, q_spec: Dict[str, Any], _pp=pair_probs) -> Dict[str, Any]:
                    inst = str(q_spec.get("instructions", ""))
                    nums = re.findall(r"Item (\d+)", inst)
                    if len(nums) >= 2:
                        a, b = int(nums[0]), int(nums[1])
                        return {"probability": _pp.get((a, b), 0.5)}
                    return {"probability": 0.5}

                client = MockDecisionClient(scorer=scorer, simulated_latency_ms=1.0)
                sorter = DecisionSorter(
                    client=client,
                    max_api_calls=1500,
                    noul_batch_size=10,
                    leaf_size=8,
                    num_pivots=7,
                    amb_margin=0.0,  # 合成検証では Stage 2 再評価を無効化
                    seed=seed + trial_idx,
                )

                plan_bin = sorter.sort_binary_insertion(items, criterion="rank")
                plan_mp = sorter.sort(items, criterion="rank")
                plan_sp = sorter.sort_sparse_hodge(items, criterion="rank", edges_per_node=6)

                tau_b = kendall_tau(true_ids, plan_bin.ordered_ids)
                tau_m = kendall_tau(true_ids, plan_mp.ordered_ids)
                tau_s = kendall_tau(true_ids, plan_sp.ordered_ids)

                taus_bin.append(tau_b)
                taus_mp.append(tau_m)
                taus_sp.append(tau_s)
                rtts_bin.append(float(plan_bin.rtt_rounds))
                rtts_mp.append(float(plan_mp.rtt_rounds))
                rtts_sp.append(float(plan_sp.rtt_rounds))

                all_tau_bin.append(tau_b)
                all_tau_mp.append(tau_m)
                all_tau_sp.append(tau_s)
                all_rtt_bin.append(float(plan_bin.rtt_rounds))
                all_rtt_mp.append(float(plan_mp.rtt_rounds))

            mean_rtt_bin = sum(rtts_bin) / trials
            mean_rtt_mp = sum(rtts_mp) / trials
            rtt_reduction = 1.0 - (mean_rtt_mp / mean_rtt_bin) if mean_rtt_bin > 0 else 0.0
            h_s1_conditions.append(
                {
                    "N": n,
                    "eta": eta,
                    "binary_insertion": {
                        "tau_mean": sum(taus_bin) / trials,
                        "tau_ci95": list(bootstrap_ci(taus_bin, seed=seed)),
                        "rtt_mean": mean_rtt_bin,
                    },
                    "multi_pivot": {
                        "tau_mean": sum(taus_mp) / trials,
                        "tau_ci95": list(bootstrap_ci(taus_mp, seed=seed)),
                        "rtt_mean": mean_rtt_mp,
                    },
                    "sparse_hodge": {
                        "tau_mean": sum(taus_sp) / trials,
                        "tau_ci95": list(bootstrap_ci(taus_sp, seed=seed)),
                        "rtt_mean": sum(rtts_sp) / trials,
                    },
                    "rtt_reduction_ratio": rtt_reduction,
                    "wilcoxon_tau_mp_vs_bin": wilcoxon_signed_rank_test(taus_mp, taus_bin),
                    "wilcoxon_rtt_mp_vs_bin": wilcoxon_signed_rank_test(rtts_bin, rtts_mp),
                }
            )

    overall_rtt_reduction = 1.0 - (sum(all_rtt_mp) / sum(all_rtt_bin))
    overall_wilcoxon_tau = wilcoxon_signed_rank_test(all_tau_mp, all_tau_bin)
    overall_wilcoxon_rtt = wilcoxon_signed_rank_test(all_rtt_bin, all_rtt_mp)

    # H_S2: 循環雑音率 gamma in {0.0, 0.1, 0.2, 0.4}
    gammas = [0.0, 0.1, 0.2, 0.4]
    h_s2_by_gamma: List[Dict[str, Any]] = []
    all_curls: List[float] = []
    all_one_minus_taus: List[float] = []
    n_h2 = 25

    for gamma in gammas:
        curls_g: List[float] = []
        omt_g: List[float] = []
        for _ in range(30):
            # 推移的スコアからペア比較を生成し、gamma の割合で循環的反転（強い逆転）を注入
            true_scores = [float(n_h2 - i) * 0.4 for i in range(n_h2)]
            edges: List[PairwiseEdge] = []
            for i in range(n_h2):
                for j in range(i + 1, n_h2):
                    diff = true_scores[i] - true_scores[j]
                    if rng.random() < gamma:
                        diff = -abs(diff) - rng.uniform(1.0, 2.5)
                    p = 1.0 / (1.0 + math.exp(-diff))
                    edges.append(PairwiseEdge(i=i, j=j, prob_i_before_j=p, log_odds=diff))
            analysis = hodge_rank(n_h2, edges)
            true_ids = [f"v_{i}" for i in range(n_h2)]
            pred_ids = [
                true_ids[idx]
                for idx in sorted(range(n_h2), key=lambda k: analysis.scores[k], reverse=True)
            ]
            tau = kendall_tau(true_ids, pred_ids)
            curls_g.append(analysis.curl_ratio)
            omt_g.append(1.0 - tau)
            all_curls.append(analysis.curl_ratio)
            all_one_minus_taus.append(1.0 - tau)

        h_s2_by_gamma.append(
            {
                "gamma": gamma,
                "curl_ratio_mean": sum(curls_g) / len(curls_g),
                "one_minus_tau_mean": sum(omt_g) / len(omt_g),
            }
        )

    pearson_r = _pearson_corr(all_curls, all_one_minus_taus)
    spearman_r = _spearman_corr_values(all_curls, all_one_minus_taus)

    return {
        "H_S1": {
            "conditions": h_s1_conditions,
            "overall_rtt_reduction_ratio": overall_rtt_reduction,
            "overall_tau_mp_mean": sum(all_tau_mp) / len(all_tau_mp),
            "overall_tau_bin_mean": sum(all_tau_bin) / len(all_tau_bin),
            "overall_tau_sp_mean": sum(all_tau_sp) / len(all_tau_sp),
            "wilcoxon_tau_mp_vs_bin": overall_wilcoxon_tau,
            "wilcoxon_rtt_mp_vs_bin": overall_wilcoxon_rtt,
            "gate_passed": (
                overall_rtt_reduction >= 0.80
                and overall_wilcoxon_tau["p_value"] < 0.01
                and (sum(all_tau_mp) / len(all_tau_mp)) >= (sum(all_tau_bin) / len(all_tau_bin))
            ),
        },
        "H_S2": {
            "by_gamma": h_s2_by_gamma,
            "pearson_curl_vs_one_minus_tau": pearson_r,
            "spearman_curl_vs_one_minus_tau": spearman_r,
            "gate_passed": spearman_r > 0.80 and pearson_r > 0.80,
        },
    }


# ---------------------------------------------------------------------------
# Exp F0: H_F1 (Open-Set Rejection) + H_F2 (Anonymized FolderView)
# ---------------------------------------------------------------------------


def _build_synthetic_folder_tree(seed: int = 42) -> Tuple[Dict[str, FolderView], Dict[str, List[str]], Dict[str, str]]:
    """深さ 3・32 葉フォルダの合成階層木を構築する。"""
    rng = random.Random(seed)
    domains = ["finance", "engineering", "legal", "hr"]
    subtopics = ["ops", "planning", "audit", "policy"]
    leaves_per_sub = ["active", "archive"]

    v_folders: Dict[str, FolderView] = {
        "root": FolderView("root", "company_root", (), (), "view_b_folder_summary")
    }
    v_children: Dict[str, List[str]] = {"root": []}
    leaf_keywords: Dict[str, str] = {}

    for d in domains:
        d_id = f"dir_{d}"
        d_samples = tuple(f"kw_{d}_{s}_doc.txt" for s in subtopics)
        d_heads = tuple(f"{d} {s} overview" for s in subtopics[:3])
        v_folders[d_id] = FolderView(d_id, d, d_samples, d_heads, "view_b_folder_summary")
        v_children["root"].append(d_id)
        v_children[d_id] = []
        for s in subtopics:
            s_id = f"dir_{d}_{s}"
            s_samples = tuple(f"kw_{d}_{s}_{lf}_doc.txt" for lf in leaves_per_sub)
            s_heads = tuple(f"{d} {s} {lf} procedure" for lf in leaves_per_sub)
            v_folders[s_id] = FolderView(s_id, f"{d}_{s}", s_samples, s_heads, "view_b_folder_summary")
            v_children[d_id].append(s_id)
            v_children[s_id] = []
            for lf in leaves_per_sub:
                leaf_id = f"leaf_{d}_{s}_{lf}"
                kw = f"kw_{d}_{s}_{lf}"
                leaf_keywords[leaf_id] = kw
                sample_files = tuple(f"{kw}_doc_{k}.txt" for k in range(1, 5))
                sample_heads = (
                    f"{kw} specification summary",
                    f"{d} {s} {lf} standard procedure",
                )
                v_folders[leaf_id] = FolderView(
                    folder_id=leaf_id,
                    folder_name=f"{d}_{s}_{lf}",
                    sample_filenames=sample_files,
                    sample_headings=sample_heads,
                    view_mode="view_b_folder_summary",
                )
                v_children[s_id].append(leaf_id)

    # 念のためランダムにシャッフルせず順序保持（32葉）
    assert len(leaf_keywords) == 32
    _ = rng
    return v_folders, v_children, leaf_keywords


def run_exp_f0(seed: int = 42) -> Dict[str, Any]:
    """Exp F0 (H_F1, H_F2) を実行する。"""
    rng = random.Random(seed)
    v_folders, v_children, leaf_keywords = _build_synthetic_folder_tree(seed=seed)
    leaf_ids = sorted(leaf_keywords.keys())

    # テスト 100 件: ID 70 件 + Open-Set 負例 30 件
    id_items: List[Tuple[SortItem, str]] = []
    for idx in range(70):
        target_leaf = leaf_ids[idx % len(leaf_ids)]
        _, d, s, lf = target_leaf.split("_", 3)
        kw = leaf_keywords[target_leaf]
        item = SortItem(
            item_id=f"id_{idx:03d}",
            title=f"memo_{idx:03d}.txt",
            preview_text=f"topic={d} sub={s} state={lf} tag={kw} internal document",
            full_text=f"topic={d} sub={s} state={lf} tag={kw} full internal document",
        )
        id_items.append((item, target_leaf))

    ood_items: List[SortItem] = []
    for idx in range(30):
        ood_items.append(
            SortItem(
                item_id=f"ood_{idx:03d}",
                title=f"unknown_{idx:03d}.txt",
                preview_text=f"external culinary recipe travel blog noise_{idx}",
                full_text=f"external culinary recipe travel blog noise_{idx}",
            )
        )

    all_items: List[SortItem] = [it for it, _ in id_items] + ood_items
    rng.shuffle(all_items)
    id_truth = {it.item_id: lf for it, lf in id_items}

    def make_scorer(noise_p: float = 0.05):
        local_rng = random.Random(seed + 100)

        def scorer(state: str, q_spec: Dict[str, Any]) -> Dict[str, Any]:
            q_type = q_spec.get("type", "choice")
            state_l = state.lower()
            is_ood = "culinary recipe" in state_l

            # state からアイテムのトピック・サブ・状態を抽出
            m_topic = re.search(r"topic=([a-z]+)\s+sub=([a-z]+)\s+state=([a-z]+)", state_l)
            t_d, t_s, t_lf = m_topic.groups() if m_topic else ("", "", "")

            if q_type == "choice":
                criteria = q_spec.get("criteria", {})
                probs: Dict[str, float] = {}
                for k, desc in criteria.items():
                    dl = desc.lower()
                    score = 0.05
                    # View B なら Files/Examples に kw や d/s/lf が含まれる
                    # View A（非匿名化）なら Folder 名に d/s/lf が含まれる
                    # View A（匿名化）なら Folder: dir_001 のみ -> 手掛かりゼロで一様分布になる
                    if t_d and (f"{t_d}_{t_s}_{t_lf}" in dl or f"kw_{t_d}_{t_s}_{t_lf}" in dl):
                        score = 0.90
                    elif t_d and (f"_{t_s}" in dl and t_d in dl):
                        score = 0.80
                    elif t_d and (f"folder: {t_d}" in dl or f"{t_d}_" in dl):
                        score = 0.75
                    if local_rng.random() < noise_p:
                        score = max(0.05, 1.0 - score)
                    probs[k] = score
                total = sum(probs.values()) or 1.0
                norm = {k: v / total for k, v in probs.items()}
                best = max(norm, key=norm.get)
                return {"choice": best, "probabilities": norm}

            # noul
            inst_l = str(q_spec.get("instructions", "")).lower()
            if "sufficient" in inst_l or "relevant evidence" in inst_l:
                return {"probability": 0.15 if is_ood else 0.85}

            if is_ood:
                return {"probability": local_rng.uniform(0.05, 0.22)}

            # Layer B: FolderView の要約（または非匿名化名）がアイテムと一致するか
            if t_d and (f"{t_d}_{t_s}_{t_lf}" in state_l.split("candidate folder")[1] if "candidate folder" in state_l else False):
                return {"probability": local_rng.uniform(0.80, 0.96)}
            return {"probability": local_rng.uniform(0.08, 0.28)}

        return scorer

    # --- H_F1: 単層 normalized vs 二層 Open-Set 仕訳（非匿名化 View B） ---
    adapter_b = FolderTreeAdapter(
        view_mode="view_b_folder_summary",
        anonymize=False,
        virtual_folders=v_folders,
        virtual_children=v_children,
        leaf_ids=set(leaf_ids),
    )
    filer_single = DecisionFiler(
        client=MockDecisionClient(scorer=make_scorer()),
        adapter=adapter_b,
        top_m=5,
        two_layer=False,
        max_api_calls=5000,
    )
    filer_two = DecisionFiler(
        client=MockDecisionClient(scorer=make_scorer()),
        adapter=adapter_b,
        top_m=5,
        tau_accept=0.65,
        tau_reject=0.40,
        two_layer=True,
        max_api_calls=5000,
    )

    plan_single = filer_single.file_items(all_items, root_id="root", criterion="Organize by topic")
    plan_two = filer_two.file_items(all_items, root_id="root", criterion="Organize by topic")

    def eval_plan(plan) -> Dict[str, Any]:
        id_correct = 0
        ood_rejected = 0
        ood_false_assign = 0
        id_flags: Dict[str, bool] = {}
        ood_reject_flags: Dict[str, bool] = {}
        for act in plan.actions:
            if act.source_id in id_truth:
                ok = act.decision == "assign" and act.target_folder_id == id_truth[act.source_id]
                id_correct += int(ok)
                id_flags[act.source_id] = ok
            else:
                rej = act.decision == "reject_open_set"
                fa = act.decision == "assign"
                ood_rejected += int(rej)
                ood_false_assign += int(fa)
                ood_reject_flags[act.source_id] = rej
        return {
            "id_accuracy": id_correct / 70.0,
            "id_ci95": list(clopper_pearson_ci(id_correct, 70)),
            "ood_recall": ood_rejected / 30.0,
            "ood_false_assignment_rate": ood_false_assign / 30.0,
            "ood_far_ci95": list(clopper_pearson_ci(ood_false_assign, 30)),
            "id_flags": id_flags,
            "ood_reject_flags": ood_reject_flags,
        }

    eval_single = eval_plan(plan_single)
    eval_two = eval_plan(plan_two)
    ood_keys = sorted(eval_single["ood_reject_flags"].keys())
    mcnemar_h_f1 = mcnemar_exact_test(
        [eval_two["ood_reject_flags"][k] for k in ood_keys],
        [eval_single["ood_reject_flags"][k] for k in ood_keys],
    )

    # --- H_F2: 匿名化フォルダ木（dir_001 等）で View A vs View B ---
    adapter_anon_a = FolderTreeAdapter(
        view_mode="view_a_name_only",
        anonymize=True,
        virtual_folders=v_folders,
        virtual_children=v_children,
        leaf_ids=set(leaf_ids),
    )
    adapter_anon_b = FolderTreeAdapter(
        view_mode="view_b_folder_summary",
        anonymize=True,
        virtual_folders=v_folders,
        virtual_children=v_children,
        leaf_ids=set(leaf_ids),
    )
    filer_anon_a = DecisionFiler(
        client=MockDecisionClient(scorer=make_scorer()),
        adapter=adapter_anon_a,
        top_m=5,
        two_layer=True,
        max_api_calls=5000,
    )
    filer_anon_b = DecisionFiler(
        client=MockDecisionClient(scorer=make_scorer()),
        adapter=adapter_anon_b,
        top_m=5,
        two_layer=True,
        max_api_calls=5000,
    )
    id_only_items = [it for it, _ in id_items]
    plan_anon_a = filer_anon_a.file_items(id_only_items, root_id="root", criterion="Organize by topic")
    plan_anon_b = filer_anon_b.file_items(id_only_items, root_id="root", criterion="Organize by topic")

    a_flags = [
        act.decision == "assign" and act.target_folder_id == id_truth[act.source_id]
        for act in plan_anon_a.actions
    ]
    b_flags = [
        act.decision == "assign" and act.target_folder_id == id_truth[act.source_id]
        for act in plan_anon_b.actions
    ]
    mcnemar_h_f2 = mcnemar_exact_test(b_flags, a_flags)

    return {
        "H_F1": {
            "single_layer": {
                k: v for k, v in eval_single.items() if k not in ("id_flags", "ood_reject_flags")
            },
            "two_layer": {
                k: v for k, v in eval_two.items() if k not in ("id_flags", "ood_reject_flags")
            },
            "mcnemar_ood_rejection": mcnemar_h_f1,
            "gate_passed": (
                eval_two["ood_false_assignment_rate"] < eval_single["ood_false_assignment_rate"]
                and mcnemar_h_f1["p_value"] < 0.001
                and eval_two["id_accuracy"] >= eval_single["id_accuracy"] - 0.05
            ),
        },
        "H_F2": {
            "view_a_anonymized": {
                "id_accuracy": sum(a_flags) / len(a_flags),
                "id_ci95": list(clopper_pearson_ci(sum(a_flags), len(a_flags))),
            },
            "view_b_anonymized": {
                "id_accuracy": sum(b_flags) / len(b_flags),
                "id_ci95": list(clopper_pearson_ci(sum(b_flags), len(b_flags))),
            },
            "mcnemar_view_b_vs_a": mcnemar_h_f2,
            "gate_passed": (
                (sum(b_flags) / len(b_flags)) > (sum(a_flags) / len(a_flags))
                and mcnemar_h_f2["p_value"] < 0.001
            ),
        },
    }


# ---------------------------------------------------------------------------
# Exp A0: Track C (Akinator Criterion Elicitation vs Random Pair Selection)
# ---------------------------------------------------------------------------


def run_exp_a0(seed: int = 42) -> Dict[str, Any]:
    """Exp A0 を実行する（M in {4, 8, 16}, 尤度ノイズ 10%, 各 40 試行）。"""
    rng = random.Random(seed)
    m_values = [4, 8, 16]
    trials = 40
    noise_rate = 0.10

    results_by_m: List[Dict[str, Any]] = []
    all_q_akinator: List[float] = []
    all_q_random: List[float] = []
    all_acc_akinator: List[bool] = []
    all_acc_random: List[bool] = []

    for m in m_values:
        q_ak_list: List[float] = []
        q_rd_list: List[float] = []
        acc_ak_list: List[bool] = []
        acc_rd_list: List[bool] = []

        # M 個の仮説に対して、各仮説を識別できる冗長性のある質問群 + 低識別質問を用意
        n_bits = int(math.ceil(math.log2(m)))
        n_informative = n_bits * 3
        n_uninformative = 8
        n_questions = n_informative + n_uninformative
        questions = [f"pair_q_{q_idx}" for q_idx in range(n_questions)]
        hypotheses = [Hypothesis(f"hyp_{h_idx}", f"Criterion {h_idx}") for h_idx in range(m)]

        # 真の尤度表 P(q=yes | h)
        true_matrix: Dict[str, Dict[str, float]] = {q: {} for q in questions}
        for q_idx, q in enumerate(questions):
            if q_idx < n_informative:
                bit_pos = q_idx % n_bits
                for h_idx, hyp in enumerate(hypotheses):
                    bit = (h_idx >> bit_pos) & 1
                    true_matrix[q][hyp.hyp_id] = 0.85 if bit == 1 else 0.15
            else:
                # 情報量の低いノイズ質問（ランダム選択の弱点を再現）
                for hyp in hypotheses:
                    true_matrix[q][hyp.hyp_id] = 0.50

        for _ in range(trials):
            true_hyp = rng.choice(hypotheses)
            # 10% 尤度ノイズを注入した観測行列
            noisy_matrix: Dict[str, Dict[str, float]] = {q: {} for q in questions}
            for q in questions:
                for hyp in hypotheses:
                    p = true_matrix[q][hyp.hyp_id]
                    if rng.random() < noise_rate:
                        p = 1.0 - p
                    noisy_matrix[q][hyp.hyp_id] = p

            def scorer(state: str, q_spec: Dict[str, Any], _nm=noisy_matrix) -> Dict[str, Any]:
                h_match = re.search(r"Hypothesis:\s*(hyp_\d+)", state)
                h_id = h_match.group(1) if h_match else "hyp_0"
                inst = str(q_spec.get("instructions", ""))
                q_match = re.search(r"(pair_q_\d+)", inst)
                q_id = q_match.group(1) if q_match else questions[0]
                return {"probability": _nm[q_id][h_id]}

            def oracle_fn(q: str, _th=true_hyp.hyp_id) -> bool:
                return true_matrix[q][_th] > 0.5

            client = MockDecisionClient(scorer=scorer)
            searcher = AkinatorSearcher(client=client, stop_confidence=0.90)
            max_q = n_bits * 2 + 4
            res_ak = searcher.run(
                hypotheses=hypotheses,
                candidate_questions=questions,
                oracle_fn=oracle_fn,
                max_questions=max_q,
            )

            # 対照群: 同じベイズ更新を「ランダム質問選択」で実施
            posterior = {h.hyp_id: 1.0 / m for h in hypotheses}
            rand_qs = list(questions)
            rng.shuffle(rand_qs)
            q_used_rd = 0
            for q in rand_qs[:max_q]:
                q_used_rd += 1
                ans_yes = oracle_fn(q)
                updated = {
                    h_id: p_h * (noisy_matrix[q][h_id] if ans_yes else (1.0 - noisy_matrix[q][h_id]))
                    for h_id, p_h in posterior.items()
                }
                norm = sum(updated.values()) or 1.0
                posterior = {k: v / norm for k, v in updated.items()}
                top_id = max(posterior, key=posterior.get)
                if posterior[top_id] >= 0.90:
                    break
            pred_rd = max(posterior, key=posterior.get)

            q_ak_list.append(float(res_ak.questions_asked))
            q_rd_list.append(float(q_used_rd))
            acc_ak_list.append(res_ak.identified_id == true_hyp.hyp_id)
            acc_rd_list.append(pred_rd == true_hyp.hyp_id)

            all_q_akinator.append(float(res_ak.questions_asked))
            all_q_random.append(float(q_used_rd))
            all_acc_akinator.append(res_ak.identified_id == true_hyp.hyp_id)
            all_acc_random.append(pred_rd == true_hyp.hyp_id)

        results_by_m.append(
            {
                "M": m,
                "akinator": {
                    "accuracy": sum(acc_ak_list) / trials,
                    "accuracy_ci95": list(clopper_pearson_ci(sum(acc_ak_list), trials)),
                    "questions_mean": sum(q_ak_list) / trials,
                    "questions_ci95": list(bootstrap_ci(q_ak_list, seed=seed)),
                },
                "random": {
                    "accuracy": sum(acc_rd_list) / trials,
                    "accuracy_ci95": list(clopper_pearson_ci(sum(acc_rd_list), trials)),
                    "questions_mean": sum(q_rd_list) / trials,
                    "questions_ci95": list(bootstrap_ci(q_rd_list, seed=seed)),
                },
                "wilcoxon_questions": wilcoxon_signed_rank_test(q_rd_list, q_ak_list),
            }
        )

    overall_wilcoxon_q = wilcoxon_signed_rank_test(all_q_random, all_q_akinator)
    overall_acc_ak = sum(all_acc_akinator) / len(all_acc_akinator)
    return {
        "by_M": results_by_m,
        "overall_akinator_accuracy": overall_acc_ak,
        "overall_random_accuracy": sum(all_acc_random) / len(all_acc_random),
        "overall_akinator_questions_mean": sum(all_q_akinator) / len(all_q_akinator),
        "overall_random_questions_mean": sum(all_q_random) / len(all_q_random),
        "wilcoxon_questions": overall_wilcoxon_q,
        "gate_passed": (
            overall_acc_ak >= 0.90
            and overall_wilcoxon_q["p_value"] < 0.001
            and (sum(all_q_akinator) < sum(all_q_random))
        ),
    }


def main() -> None:
    """Phase 5 合成実験一式を実行し、JSON へ保存する。"""
    exp_s0 = run_exp_s0(seed=42)
    exp_f0 = run_exp_f0(seed=42)
    exp_a0 = run_exp_a0(seed=42)

    payload = {
        "seed": 42,
        "api_cost_usd": 0.0,
        "exp_s0": exp_s0,
        "exp_f0": exp_f0,
        "exp_a0": exp_a0,
        "all_gates_passed": bool(
            exp_s0["H_S1"]["gate_passed"]
            and exp_s0["H_S2"]["gate_passed"]
            and exp_f0["H_F1"]["gate_passed"]
            and exp_f0["H_F2"]["gate_passed"]
            and exp_a0["gate_passed"]
        ),
    }
    RESULTS_PATH.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Saved results to {RESULTS_PATH}")
    print(
        json.dumps(
            {
                "H_S1_passed": exp_s0["H_S1"]["gate_passed"],
                "H_S2_passed": exp_s0["H_S2"]["gate_passed"],
                "H_F1_passed": exp_f0["H_F1"]["gate_passed"],
                "H_F2_passed": exp_f0["H_F2"]["gate_passed"],
                "A0_passed": exp_a0["gate_passed"],
                "all_gates_passed": payload["all_gates_passed"],
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
