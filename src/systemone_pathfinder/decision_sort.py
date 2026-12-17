"""System 1 デシジョンモデルを用いたデシジョンソート（Semantic Sorting）モジュール。

主な機能:
- 連続確率 HodgeRank と非推移性エネルギー比（CurlRatio）の stdlib 実装
- 比較ベースラインとしての Bradley-Terry MM アルゴリズム
- 1リクエスト並列 noul（最大 10 問）を活用した Multi-Pivot 並列分割ソート
- 曖昧ペア（p が 0.5 付近）のみ全文へ深読みする Progressive Context
- ペア比較キャッシュおよび max_api_calls 上限による API 暴走防止
"""

from __future__ import annotations

import logging
import math
import random
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from .calibration import apply_binary_temperature_scaling, clip_prob
from .client import ContentPart, DecisionClient, StateInput

logger = logging.getLogger(__name__)


class _BudgetExceeded(Exception):
    """Raised internally when the parallel path hits max_api_calls."""


@dataclass(frozen=True)
class SortItem:
    """ソート対象アイテム。

    ``content_parts`` は v0.6.0 の後方互換マルチモーダル拡張であり、既定は空タプル。
    画像・PDF を添付する場合のみ ``ContentPart.image/pdf`` を格納する。
    """

    item_id: str
    title: str
    preview_text: str
    full_text: str
    metadata: Dict[str, Any] = field(default_factory=dict)
    content_parts: Tuple[ContentPart, ...] = ()

    @property
    def has_media(self) -> bool:
        """非テキストの ContentPart を 1 つ以上持つか。"""
        return any(p.kind != "text" for p in self.content_parts)


@dataclass(frozen=True)
class PairwiseEdge:
    """ペア比較グラフ上の有向確率エッジ。"""

    i: int
    j: int
    prob_i_before_j: float
    log_odds: float
    stage_used: int = 1


@dataclass(frozen=True)
class HodgeAnalysis:
    """HodgeRank による最小二乗スコアと非推移性診断結果。"""

    scores: List[float]
    curl_ratio: float
    high_curl_edges: List[Tuple[int, int, float]]


@dataclass
class SortPlan:
    """デシジョンソートの実行計画・結果（Layer 1 -> Layer 2 契約）。"""

    ordered_ids: List[str]
    scores: Dict[str, float]
    curl_ratio: float
    ambiguous_pairs: List[Tuple[str, str, float]]
    api_calls: int
    rtt_rounds: int
    stage2_escalations: int
    total_latency_ms: float
    total_input_tokens: int
    total_output_tokens: int
    criterion_summary: str = ""

    def to_dict(self) -> Dict[str, Any]:
        """Layer 2（UI/UX 層）向けの JSON シリアライズ可能辞書を返す。"""
        has_cycle = self.curl_ratio > 0.15
        ambiguous_ids = {item_id for a, b, _ in self.ambiguous_pairs for item_id in (a, b)}
        reason = "cycle_detected" if has_cycle else "ambiguous_order"

        return {
            "schema_version": "1.0",
            "task_type": "decision_sort",
            "criterion_summary": self.criterion_summary,
            "confidence_warning": has_cycle or len(self.ambiguous_pairs) > 0,
            "needs_user_clarification": [
                {
                    "pair_ids": [a, b],
                    "prompt": f"どちらを先に並べますか？ ({a} vs {b})",
                    "reason_code": reason,
                }
                for a, b, _ in self.ambiguous_pairs
            ],
            "plan": [
                {
                    "item_id": item_id,
                    "rank_or_folder": str(rank),
                    "status": "needs_review" if item_id in ambiguous_ids else "confident",
                }
                for rank, item_id in enumerate(self.ordered_ids, start=1)
            ],
            "metrics": {
                "curl_ratio": self.curl_ratio,
                "api_calls": self.api_calls,
                "rtt_rounds": self.rtt_rounds,
                "stage2_escalations": self.stage2_escalations,
                "total_latency_ms": self.total_latency_ms,
                "total_input_tokens": self.total_input_tokens,
                "total_output_tokens": self.total_output_tokens,
            },
        }


def kendall_tau(true_order: Sequence[str], pred_order: Sequence[str]) -> float:
    """正解順序と予測順序の間の Kendall's tau を計算する（stdlib のみ）。

    Args:
        true_order: 正解のアイテム ID 順（先頭が最上位）。
        pred_order: 予測されたアイテム ID 順。

    Returns:
        [-1.0, 1.0] の Kendall's tau。
    """
    n = len(true_order)
    if n != len(pred_order):
        raise ValueError("true_order and pred_order must have the same length")
    if n < 2:
        return 1.0

    rank_true = {item_id: idx for idx, item_id in enumerate(true_order)}
    pred_ranks = [rank_true[item_id] for item_id in pred_order]

    concordant = 0
    discordant = 0
    for i in range(n):
        ri = pred_ranks[i]
        for j in range(i + 1, n):
            if ri < pred_ranks[j]:
                concordant += 1
            elif ri > pred_ranks[j]:
                discordant += 1

    total = concordant + discordant
    if total == 0:
        return 0.0
    return (concordant - discordant) / total


def spearman_rho(true_order: Sequence[str], pred_order: Sequence[str]) -> float:
    """正解順序と予測順序の間の Spearman's rho を計算する（stdlib のみ）。

    Args:
        true_order: 正解のアイテム ID 順。
        pred_order: 予測されたアイテム ID 順。

    Returns:
        [-1.0, 1.0] の Spearman's rho。
    """
    n = len(true_order)
    if n != len(pred_order):
        raise ValueError("true_order and pred_order must have the same length")
    if n < 2:
        return 1.0

    rank_true = {item_id: idx for idx, item_id in enumerate(true_order)}
    rank_pred = {item_id: idx for idx, item_id in enumerate(pred_order)}
    sq_diff_sum = sum((rank_true[item_id] - rank_pred[item_id]) ** 2 for item_id in true_order)
    return 1.0 - (6.0 * sq_diff_sum) / (n * (n * n - 1))


def hodge_rank(
    n_items: int,
    edges: Sequence[PairwiseEdge],
    max_iter: int = 500,
    tol: float = 1e-7,
    top_k_curl: int = 5,
) -> HodgeAnalysis:
    """連続確率ペア比較グラフ上で HodgeRank 最小二乗スコアと CurlRatio を算出する。

    Args:
        n_items: アイテム総数。
        edges: 観測された PairwiseEdge の列。
        max_iter: ガウス・ザイデル反復の最大回数。
        tol: 収束判定閾値。
        top_k_curl: 残差上位として返すエッジ数。

    Returns:
        HodgeAnalysis インスタンス。
    """
    if n_items <= 0:
        return HodgeAnalysis(scores=[], curl_ratio=0.0, high_curl_edges=[])
    if not edges:
        return HodgeAnalysis(scores=[0.0] * n_items, curl_ratio=0.0, high_curl_edges=[])

    adj: List[List[Tuple[int, float]]] = [[] for _ in range(n_items)]
    b = [0.0] * n_items
    deg = [0] * n_items

    for edge in edges:
        if edge.i == edge.j:
            continue
        adj[edge.i].append((edge.j, edge.log_odds))
        adj[edge.j].append((edge.i, -edge.log_odds))
        b[edge.i] += edge.log_odds
        b[edge.j] -= edge.log_odds
        deg[edge.i] += 1
        deg[edge.j] += 1

    scores = [0.0] * n_items
    for _ in range(max_iter):
        max_diff = 0.0
        for i in range(n_items):
            if deg[i] == 0:
                continue
            neighbor_sum = sum(scores[j] for j, _ in adj[i])
            new_val = (b[i] + neighbor_sum) / deg[i]
            diff = abs(new_val - scores[i])
            if diff > max_diff:
                max_diff = diff
            scores[i] = new_val

        mean_s = sum(scores) / n_items
        scores = [v - mean_s for v in scores]
        if max_diff < tol:
            break

    total_energy = sum(e.log_odds * e.log_odds for e in edges)
    residuals: List[Tuple[int, int, float]] = []
    residual_energy = 0.0
    for e in edges:
        res = e.log_odds - (scores[e.i] - scores[e.j])
        residual_energy += res * res
        residuals.append((e.i, e.j, abs(res)))

    curl_ratio = residual_energy / total_energy if total_energy > 1e-12 else 0.0
    residuals.sort(key=lambda x: x[2], reverse=True)
    return HodgeAnalysis(
        scores=scores,
        curl_ratio=min(1.0, max(0.0, curl_ratio)),
        high_curl_edges=residuals[:top_k_curl],
    )


def bradley_terry_mm(
    n_items: int,
    edges: Sequence[PairwiseEdge],
    max_iter: int = 500,
    tol: float = 1e-7,
) -> List[float]:
    """Bradley-Terry MM アルゴリズムで各要素の対数強さスコアを推定する。

    Args:
        n_items: アイテム総数。
        edges: 観測された PairwiseEdge の列。
        max_iter: MM 反復の最大回数。
        tol: 収束判定閾値。

    Returns:
        対数スコア列（大きいほど上位）。
    """
    if n_items <= 0:
        return []
    if not edges:
        return [0.0] * n_items

    wins = [0.0] * n_items
    neighbors: List[List[int]] = [[] for _ in range(n_items)]
    for e in edges:
        if e.i == e.j:
            continue
        p = min(max(e.prob_i_before_j, 1e-6), 1.0 - 1e-6)
        wins[e.i] += p
        wins[e.j] += 1.0 - p
        neighbors[e.i].append(e.j)
        neighbors[e.j].append(e.i)

    w = [1.0] * n_items
    for _ in range(max_iter):
        new_w = list(w)
        for i in range(n_items):
            if not neighbors[i]:
                continue
            denom = sum(1.0 / (w[i] + w[j]) for j in neighbors[i])
            if denom > 0.0:
                new_w[i] = max(1e-9, wins[i] / denom)
        total = sum(new_w)
        if total > 0.0:
            scale = n_items / total
            new_w = [v * scale for v in new_w]
        max_diff = max(abs(new_w[i] - w[i]) for i in range(n_items))
        w = new_w
        if max_diff < tol:
            break

    log_scores = [math.log(max(v, 1e-12)) for v in w]
    mean_ls = sum(log_scores) / n_items
    return [v - mean_ls for v in log_scores]


class DecisionSorter:
    """Multi-Pivot 並列分割＋HodgeRank＋Progressive Context によるデシジョンソートエンジン。"""

    def __init__(
        self,
        client: DecisionClient,
        max_api_calls: int = 500,
        noul_batch_size: int = 10,
        leaf_size: int = 8,
        num_pivots: int = 7,
        amb_margin: float = 0.15,
        boundary_margin: float = 0.35,
        symmetric_eval: bool = False,
        temperature: float = 1.0,
        prob_epsilon: float = 1e-4,
        seed: int = 42,
        stage1_max_chars: int = 300,
        stage2_max_chars: int = 1800,
        adaptive_stage2_ratio: float = 0.0,
        force_full_context: bool = False,
        max_workers: int = 1,
        pair_prior_fn: Optional[Callable[[SortItem, SortItem], float]] = None,
    ) -> None:
        if noul_batch_size < 1 or noul_batch_size > 10:
            raise ValueError("noul_batch_size must be in [1, 10]")
        self._client = client
        self._max_api_calls = max_api_calls
        self._noul_batch_size = noul_batch_size
        self._leaf_size = leaf_size
        self._num_pivots = num_pivots
        self._amb_margin = amb_margin
        self._boundary_margin = boundary_margin
        self._symmetric_eval = symmetric_eval
        self._temperature = temperature
        self._epsilon = prob_epsilon
        self._seed = seed
        self._stage1_max_chars = max(50, stage1_max_chars)
        self._stage2_max_chars = max(self._stage1_max_chars, stage2_max_chars)
        self._adaptive_stage2_ratio = max(0.0, adaptive_stage2_ratio)
        self._force_full_context = force_full_context
        # 1 で完全逐次（決定論的・後方互換）。2〜4 で独立な比較を並列化する。
        self._max_workers = min(4, max(1, int(max_workers)))
        self._pair_prior_fn = pair_prior_fn
        self._lock = threading.Lock()

        # 実行単位の状態（sort 呼び出しごとに初期化）
        self._pair_cache: Dict[Tuple[str, str, int], float] = {}
        self._api_calls = 0
        self._stage2_escalations = 0
        self._total_latency_ms = 0.0
        self._total_input_tokens = 0
        self._total_output_tokens = 0
        self._observed_edges: Dict[Tuple[str, str], Tuple[float, int]] = {}

    def _reset_run_state(self) -> None:
        self._pair_cache.clear()
        self._api_calls = 0
        self._stage2_escalations = 0
        self._total_latency_ms = 0.0
        self._total_input_tokens = 0
        self._total_output_tokens = 0
        self._observed_edges.clear()

    def sort(
        self,
        items: Sequence[SortItem],
        criterion: str,
        anchor_examples: Sequence[Tuple[str, bool]] = (),
    ) -> SortPlan:
        """Multi-Pivot 並列分割ソートと HodgeRank でアイテム列を整列する。

        Args:
            items: ソート対象 SortItem 列。
            criterion: ソート基準（自然言語）。
            anchor_examples: CriterionElicitor 等から得た基準アンカー例示。

        Returns:
            SortPlan インスタンス。
        """
        self._reset_run_state()
        n = len(items)
        if n == 0:
            return SortPlan(
                ordered_ids=[],
                scores={},
                curl_ratio=0.0,
                ambiguous_pairs=[],
                api_calls=0,
                rtt_rounds=0,
                stage2_escalations=0,
                total_latency_ms=0.0,
                total_input_tokens=0,
                total_output_tokens=0,
                criterion_summary=criterion,
            )
        if n == 1:
            only = items[0]
            return SortPlan(
                ordered_ids=[only.item_id],
                scores={only.item_id: 0.0},
                curl_ratio=0.0,
                ambiguous_pairs=[],
                api_calls=0,
                rtt_rounds=0,
                stage2_escalations=0,
                total_latency_ms=0.0,
                total_input_tokens=0,
                total_output_tokens=0,
                criterion_summary=criterion,
            )

        rng = random.Random(self._seed)
        anchors_text = self._format_anchors(anchor_examples)
        ordered_items, rtt_rounds = self._multi_pivot_sort(
            list(items), criterion, anchors_text, rng
        )
        return self._build_sort_plan(items, ordered_items, rtt_rounds, criterion)

    def sort_binary_insertion(
        self,
        items: Sequence[SortItem],
        criterion: str,
        anchor_examples: Sequence[Tuple[str, bool]] = (),
    ) -> SortPlan:
        """比較用ベースライン：逐次二分挿入ソート（高 RTT）。"""
        self._reset_run_state()
        n = len(items)
        if n <= 1:
            return self._build_sort_plan(items, list(items), 0, criterion)

        anchors_text = self._format_anchors(anchor_examples)
        sorted_list: List[SortItem] = [items[0]]
        rtt_rounds = 0

        for idx in range(1, n):
            cand = items[idx]
            lo, hi = 0, len(sorted_list)
            while lo < hi:
                if self._api_calls >= self._max_api_calls:
                    break
                mid = (lo + hi) // 2
                rtt_rounds += 1
                p_cand_before_mid, _ = self._compare_single_pair(
                    cand, sorted_list[mid], criterion, anchors_text
                )
                if p_cand_before_mid >= 0.5:
                    hi = mid
                else:
                    lo = mid + 1
            sorted_list.insert(lo, cand)

        return self._build_sort_plan(items, sorted_list, rtt_rounds, criterion)

    def sort_sparse_hodge(
        self,
        items: Sequence[SortItem],
        criterion: str,
        edges_per_node: int = 4,
        anchor_examples: Sequence[Tuple[str, bool]] = (),
    ) -> SortPlan:
        """比較用ベースライン：スパースランダムグラフ＋HodgeRank ソート。"""
        self._reset_run_state()
        n = len(items)
        if n <= 1:
            return self._build_sort_plan(items, list(items), 0, criterion)

        rng = random.Random(self._seed)
        anchors_text = self._format_anchors(anchor_examples)
        pair_set: set[Tuple[int, int]] = set()
        for i in range(n):
            others = [j for j in range(n) if j != i]
            k = min(edges_per_node, len(others))
            for j in rng.sample(others, k):
                a, b = (i, j) if i < j else (j, i)
                pair_set.add((a, b))

        pairs = [(items[a], items[b]) for a, b in sorted(pair_set)]
        self._compare_pairs_batched(pairs, criterion, anchors_text)
        # 全ペア独立のため並列実行可能（1 ラウンド）
        rtt_rounds = 1 if pairs else 0
        plan = self._build_sort_plan(items, list(items), rtt_rounds, criterion)
        # Hodge スコア降順で並べ直す
        ordered_ids = sorted(plan.scores.keys(), key=lambda x: plan.scores[x], reverse=True)
        plan.ordered_ids = ordered_ids
        return plan

    def _multi_pivot_sort(
        self,
        items: List[SortItem],
        criterion: str,
        anchors_text: str,
        rng: random.Random,
    ) -> Tuple[List[SortItem], int]:
        """Multi-Pivot 並列分割ソートの再帰本体。"""
        n = len(items)
        if n <= 1:
            return items, 0

        if n <= self._leaf_size:
            pairs: List[Tuple[SortItem, SortItem]] = []
            for i in range(n):
                for j in range(i + 1, n):
                    pairs.append((items[i], items[j]))
            self._compare_pairs_batched(pairs, criterion, anchors_text)
            ordered = self._order_subset_by_hodge(items)
            return ordered, 1 if pairs else 0

        k = min(self._num_pivots, max(2, n - 1))
        pivot_indices = set(rng.sample(range(n), k))
        pivots = [items[i] for i in range(n) if i in pivot_indices]
        rest = [items[i] for i in range(n) if i not in pivot_indices]

        # ステップ 1: ピボット間の全ペア比較でアンカー列を確定（並列 1 ラウンド）
        pivot_pairs = [
            (pivots[i], pivots[j])
            for i in range(len(pivots))
            for j in range(i + 1, len(pivots))
        ]
        self._compare_pairs_batched(pivot_pairs, criterion, anchors_text)
        ordered_pivots = self._order_subset_by_hodge(pivots)
        rounds = 1 if pivot_pairs else 0

        # ステップ 2: 残り各要素 x に対し K 個のピボットとの比較を 1 リクエスト並列実行（+1 RTT ラウンド）
        buckets: List[List[SortItem]] = [[] for _ in range(k + 1)]
        boundary_candidates: List[Tuple[SortItem, int]] = []
        if rest and self._api_calls < self._max_api_calls:
            rounds += 1
            if self._max_workers > 1 and len(rest) > 1:
                with ThreadPoolExecutor(max_workers=self._max_workers) as pool:
                    prob_results = list(
                        pool.map(
                            lambda x: self._compare_item_against_pivots_safe(
                                x, ordered_pivots, criterion, anchors_text
                            ),
                            rest,
                        )
                    )
            else:
                prob_results = [
                    self._compare_item_against_pivots(x, ordered_pivots, criterion, anchors_text)
                    for x in rest
                ]
            for x, probs_after in zip(rest, prob_results):
                if probs_after is None:
                    buckets[k // 2].append(x)
                    continue
                hat_b = sum(probs_after)
                b_idx = min(k, max(0, round(hat_b)))
                buckets[b_idx].append(x)
                # バケット境界付近のみ記録（後段の局所検証用）
                if b_idx < k and abs(hat_b - (b_idx + 0.5)) < self._boundary_margin:
                    boundary_candidates.append((x, b_idx))

        # ステップ 3: バケット間の再帰ソート（全バケット並列のため深さは max）
        max_child_rounds = 0
        sorted_buckets: List[List[SortItem]] = []
        for b_idx in range(k + 1):
            sub_items = buckets[b_idx]
            if len(sub_items) > 1 and self._api_calls < self._max_api_calls:
                sub_sorted, sub_rounds = self._multi_pivot_sort(
                    sub_items, criterion, anchors_text, rng
                )
                max_child_rounds = max(max_child_rounds, sub_rounds)
                sorted_buckets.append(sub_sorted)
            else:
                sorted_buckets.append(sub_items)
        rounds += max_child_rounds

        # ピボットとバケットを結合
        merged: List[SortItem] = []
        for b_idx in range(k + 1):
            merged.extend(sorted_buckets[b_idx])
            if b_idx < k:
                merged.append(ordered_pivots[b_idx])

        # 境界付近の局所検証（隣接要素と1ラウンドだけ局所補正）
        if boundary_candidates and self._api_calls < self._max_api_calls:
            pos_map = {item.item_id: idx for idx, item in enumerate(merged)}
            local_pairs: List[Tuple[SortItem, SortItem]] = []
            for cand, _ in boundary_candidates:
                pos = pos_map[cand.item_id]
                if pos > 0:
                    local_pairs.append((merged[pos - 1], cand))
                if pos + 1 < len(merged):
                    local_pairs.append((cand, merged[pos + 1]))
            if local_pairs:
                self._compare_pairs_batched(local_pairs, criterion, anchors_text)
                rounds += 1
                merged = self._order_subset_by_hodge(merged)

        return merged, rounds

    def _compare_item_against_pivots_safe(
        self,
        item: SortItem,
        pivots: Sequence[SortItem],
        criterion: str,
        anchors_text: str,
    ) -> Optional[List[float]]:
        """Parallel worker wrapper: returns None when the API budget is exhausted."""
        try:
            return self._compare_item_against_pivots(item, pivots, criterion, anchors_text)
        except _BudgetExceeded:
            return None

    def _compare_item_against_pivots(
        self,
        item: SortItem,
        pivots: Sequence[SortItem],
        criterion: str,
        anchors_text: str,
    ) -> List[float]:
        """1 リクエストの並列 noul（最大 10 問）で item が各ピボットより後か一括判定する。"""
        probs_after: List[float] = []
        for start in range(0, len(pivots), self._noul_batch_size):
            batch_pivots = pivots[start : start + self._noul_batch_size]
            # キャッシュ済みがあれば再利用、未キャッシュのみ問い合わせ
            uncached = [
                (idx, p)
                for idx, p in enumerate(batch_pivots)
                if (item.item_id, p.item_id, 1) not in self._pair_cache
                and (p.item_id, item.item_id, 1) not in self._pair_cache
            ]
            if uncached and self._api_calls < self._max_api_calls:
                pivot_lines = "\n".join(
                    f"- Pivot {idx} ({p.title}): {self._item_text(p, stage=1)}"
                    for idx, p in uncached
                )
                state = (
                    f"Criterion: {criterion}\n"
                    f"{anchors_text}"
                    f"Target Item ({item.title}): {self._item_text(item, stage=1)}\n"
                    f"Pivots:\n{pivot_lines}"
                )
                questions = {
                    f"before_{idx}": {
                        "type": "noul",
                        "instructions": (
                            f"Under the Criterion, should Target '{item.title}' "
                            f"come BEFORE Pivot {idx} '{p.title}'?"
                        ),
                    }
                    for idx, p in uncached
                }
                state_with_media = self._attach_media(state, [item] + [p for _, p in uncached])
                resp = self._call_client(state_with_media, questions)
                ambiguous_to_escalate: List[Tuple[int, SortItem]] = []
                for idx, p in uncached:
                    raw_p = self._extract_noul(resp.answers.get(f"before_{idx}", {}))
                    p_model = self._calibrate_prob(raw_p)
                    p_before = self._apply_pair_prior(item, p, p_model)
                    self._record_edge(item.item_id, p.item_id, p_before, stage=1)
                    if self._should_escalate_pair(item, p, p_model):
                        ambiguous_to_escalate.append((idx, p))

                if ambiguous_to_escalate and self._api_calls < self._max_api_calls:
                    self._escalate_to_stage2(
                        [(item, p) for _, p in ambiguous_to_escalate],
                        criterion,
                        anchors_text,
                    )

            for p in batch_pivots:
                p_before = self._get_cached_prob(item.item_id, p.item_id)
                probs_after.append(1.0 - p_before)

        return probs_after

    def _compare_pairs_batched(
        self,
        pairs: Sequence[Tuple[SortItem, SortItem]],
        criterion: str,
        anchors_text: str,
    ) -> None:
        """複数ペアを最大 noul_batch_size 問ずつ並列 noul リクエストで評価する。"""
        uncached = [
            (a, b)
            for a, b in pairs
            if (a.item_id, b.item_id, 1) not in self._pair_cache
            and (b.item_id, a.item_id, 1) not in self._pair_cache
        ]
        for start in range(0, len(uncached), self._noul_batch_size):
            if self._api_calls >= self._max_api_calls:
                break
            batch = uncached[start : start + self._noul_batch_size]
            pair_lines = "\n".join(
                f"- Pair {i}: A='{a.title}' ({self._item_text(a, stage=1)}) vs B='{b.title}' ({self._item_text(b, stage=1)})"
                for i, (a, b) in enumerate(batch)
            )
            state = f"Criterion: {criterion}\n{anchors_text}Pairs:\n{pair_lines}"
            questions = {
                f"cmp_{i}": {
                    "type": "noul",
                    "instructions": (
                        f"Under the Criterion, in Pair {i}, should A '{a.title}' "
                        f"come BEFORE B '{b.title}'?"
                    ),
                }
                for i, (a, b) in enumerate(batch)
            }
            media_items = [it for pair in batch for it in pair]
            state_with_media = self._attach_media(state, media_items)
            resp = self._call_client(state_with_media, questions)

            to_escalate: List[Tuple[SortItem, SortItem]] = []
            for i, (a, b) in enumerate(batch):
                raw_p = self._extract_noul(resp.answers.get(f"cmp_{i}", {}))
                p_model = self._calibrate_prob(raw_p)
                if self._symmetric_eval and self._api_calls < self._max_api_calls:
                    p_ba, _ = self._compare_single_pair_raw(b, a, criterion, anchors_text, stage=1)
                    p_model = clip_prob(0.5 * (p_model + (1.0 - p_ba)), self._epsilon)
                p_ab = self._apply_pair_prior(a, b, p_model)
                self._record_edge(a.item_id, b.item_id, p_ab, stage=1)
                if self._should_escalate_pair(a, b, p_model):
                    to_escalate.append((a, b))

            if to_escalate and self._api_calls < self._max_api_calls:
                self._escalate_to_stage2(to_escalate, criterion, anchors_text)

    def _compare_single_pair(
        self,
        a: SortItem,
        b: SortItem,
        criterion: str,
        anchors_text: str,
    ) -> Tuple[float, int]:
        """単一ペアを比較し、曖昧時は Stage 2（full_text）へエスカレーションする。"""
        cached = self._lookup_cached_prob(a.item_id, b.item_id)
        if cached is not None:
            return cached

        p_model, stage = self._compare_single_pair_raw(a, b, criterion, anchors_text, stage=1)
        p_ab = self._apply_pair_prior(a, b, p_model)
        if self._should_escalate_pair(a, b, p_model) and self._api_calls < self._max_api_calls:
            self._escalate_to_stage2([(a, b)], criterion, anchors_text)
            p_ab, stage = self._lookup_cached_prob(a.item_id, b.item_id) or (p_ab, stage)
        else:
            self._record_edge(a.item_id, b.item_id, p_ab, stage=stage)
        return p_ab, stage

    def _compare_single_pair_raw(
        self,
        a: SortItem,
        b: SortItem,
        criterion: str,
        anchors_text: str,
        stage: int,
    ) -> Tuple[float, int]:
        """指定ステージのテキストで単一ペアの確率を取得する。"""
        text_a = self._item_text(a, stage=stage)
        text_b = self._item_text(b, stage=stage)
        state = (
            f"Criterion: {criterion}\n"
            f"{anchors_text}"
            f"Item A ({a.title}): {text_a}\n"
            f"Item B ({b.title}): {text_b}"
        )
        questions = {
            "cmp": {
                "type": "noul",
                "instructions": f"Under the Criterion, should A '{a.title}' come BEFORE B '{b.title}'?",
            }
        }
        state_with_media = self._attach_media(state, [a, b])
        resp = self._call_client(state_with_media, questions)
        raw_p = self._extract_noul(resp.answers.get("cmp", {}))
        return self._calibrate_prob(raw_p), stage

    def _escalate_to_stage2(
        self,
        pairs: Sequence[Tuple[SortItem, SortItem]],
        criterion: str,
        anchors_text: str,
    ) -> None:
        """曖昧ペアのみ Stage 2（full_text ヘッド・テール抽出）で再評価する（Progressive Context）。"""
        batches = [
            pairs[start : start + self._noul_batch_size]
            for start in range(0, len(pairs), self._noul_batch_size)
        ]
        if self._max_workers > 1 and len(batches) > 1:
            with ThreadPoolExecutor(max_workers=self._max_workers) as pool:
                list(pool.map(lambda b: self._escalate_batch(b, criterion, anchors_text), batches))
        else:
            for batch in batches:
                self._escalate_batch(batch, criterion, anchors_text)

    def _escalate_batch(
        self,
        batch: Sequence[Tuple[SortItem, SortItem]],
        criterion: str,
        anchors_text: str,
    ) -> None:
        if self._api_calls >= self._max_api_calls:
            return
        pair_lines = "\n".join(
            f"- Pair {i}: A='{a.title}' ({self._item_text(a, stage=2)}) vs B='{b.title}' ({self._item_text(b, stage=2)})"
            for i, (a, b) in enumerate(batch)
        )
        state = f"Criterion: {criterion}\n{anchors_text}Full Context Pairs:\n{pair_lines}"
        questions = {
            f"cmp2_{i}": {
                "type": "noul",
                "instructions": (
                    f"Under the Criterion, in Pair {i}, should A '{a.title}' "
                    f"come BEFORE B '{b.title}'?"
                ),
            }
            for i, (a, b) in enumerate(batch)
        }
        try:
            media_items = [it for pair in batch for it in pair]
            resp = self._call_client(self._attach_media(state, media_items), questions)
        except _BudgetExceeded:
            return
        for i, (a, b) in enumerate(batch):
            with self._lock:
                self._stage2_escalations += 1
            raw_p = self._extract_noul(resp.answers.get(f"cmp2_{i}", {}))
            p_model = self._calibrate_prob(raw_p)
            p_ab = self._apply_pair_prior(a, b, p_model)
            self._record_edge(a.item_id, b.item_id, p_ab, stage=2)

    @staticmethod
    def _clip_head_tail(text: str, max_chars: int) -> str:
        """長文から先頭と末尾の両方を保持して指定文字数以内に切り出す。"""
        if len(text) <= max_chars:
            return text
        sep = " ... "
        budget = max(20, max_chars - len(sep))
        head = budget // 2
        tail = budget - head
        return f"{text[:head]}{sep}{text[-tail:]}"

    def _item_text(self, item: SortItem, stage: int) -> str:
        """ステージと設定に応じたテキスト抜粋を返す。"""
        if stage >= 2 or self._force_full_context:
            return self._clip_head_tail(item.full_text, self._stage2_max_chars)
        return item.preview_text[: self._stage1_max_chars]

    def _should_escalate_pair(self, a: SortItem, b: SortItem, p_ab: float) -> bool:
        """Progressive Context の Stage 2 エスカレーション適応ゲート判定。"""
        if self._force_full_context or self._amb_margin <= 0.0:
            return False
        if abs(p_ab - 0.5) >= self._amb_margin:
            return False
        # 追加コンテキストが存在しないペアへの無駄な再評価を防止
        has_extra = (a.full_text != a.preview_text) or (b.full_text != b.preview_text)
        if not has_extra:
            return False
        if self._adaptive_stage2_ratio > 0.0:
            ratio_a = len(a.full_text) / max(1, len(a.preview_text))
            ratio_b = len(b.full_text) / max(1, len(b.preview_text))
            if max(ratio_a, ratio_b) < self._adaptive_stage2_ratio:
                return False
        return True

    @staticmethod
    def _attach_media(state: str, items: Sequence[SortItem]) -> StateInput:
        """アイテムに視覚 ContentPart があれば state のテキストパートの後ろへ添付する。

        重複する添付は 1 リクエスト内で 1 回にまとめる（高 M バッチのトークン節約・順序安定）。
        """
        seen: set[str] = set()
        parts: List[ContentPart] = []
        for item in items:
            for part in item.content_parts:
                if part.kind == "text":
                    continue
                key = f"{part.kind}:{part.filename or ''}:{len(part.data or b'')}:{hash(part.data or b'')}"
                if key in seen:
                    continue
                seen.add(key)
                parts.append(part)
        if not parts:
            return state
        return [ContentPart.text_part(state), *parts]

    def _call_client(self, state: StateInput, questions: Dict[str, Dict[str, Any]]) -> Any:
        if self._max_workers > 1:
            with self._lock:
                if self._api_calls >= self._max_api_calls:
                    raise _BudgetExceeded()
                self._api_calls += 1
        else:
            self._api_calls += 1
        resp = self._client.decide(state=state, questions=questions)
        if self._max_workers > 1:
            with self._lock:
                self._total_latency_ms += getattr(resp, "latency_ms", 0.0)
                self._total_input_tokens += getattr(resp, "input_tokens", 0)
                self._total_output_tokens += getattr(resp, "output_tokens", 0)
        else:
            self._total_latency_ms += getattr(resp, "latency_ms", 0.0)
            self._total_input_tokens += getattr(resp, "input_tokens", 0)
            self._total_output_tokens += getattr(resp, "output_tokens", 0)
        return resp

    def _calibrate_prob(self, raw_p: float) -> float:
        p = clip_prob(raw_p, self._epsilon)
        if not math.isclose(self._temperature, 1.0, rel_tol=1e-9):
            p = apply_binary_temperature_scaling(p, self._temperature, self._epsilon)
        return p

    def _apply_pair_prior(self, a: SortItem, b: SortItem, p_ab: float) -> float:
        """ログオッズ空間でペア事前バイアス（例: 記録時刻・到着順）を統合する。"""
        if self._pair_prior_fn is None:
            return p_ab
        prior_lo = float(self._pair_prior_fn(a, b))
        if math.isclose(prior_lo, 0.0, abs_tol=1e-12):
            return p_ab
        safe_p = clip_prob(p_ab, self._epsilon)
        lo = math.log(safe_p / (1.0 - safe_p)) + prior_lo
        lo = max(-30.0, min(30.0, lo))
        return clip_prob(1.0 / (1.0 + math.exp(-lo)), self._epsilon)

    def _record_edge(self, id_a: str, id_b: str, p_ab: float, stage: int) -> None:
        safe_p = clip_prob(p_ab, self._epsilon)
        key = (id_a, id_b) if id_a < id_b else (id_b, id_a)
        stored_p = safe_p if id_a < id_b else (1.0 - safe_p)
        with self._lock:
            self._pair_cache[(id_a, id_b, stage)] = safe_p
            self._pair_cache[(id_b, id_a, stage)] = 1.0 - safe_p
            self._observed_edges[key] = (stored_p, stage)

    def _lookup_cached_prob(self, id_a: str, id_b: str) -> Tuple[float, int] | None:
        if (id_a, id_b, 2) in self._pair_cache:
            return self._pair_cache[(id_a, id_b, 2)], 2
        if (id_a, id_b, 1) in self._pair_cache:
            return self._pair_cache[(id_a, id_b, 1)], 1
        return None

    def _get_cached_prob(self, id_a: str, id_b: str) -> float:
        found = self._lookup_cached_prob(id_a, id_b)
        return found[0] if found is not None else 0.5

    def _order_subset_by_hodge(self, subset: Sequence[SortItem]) -> List[SortItem]:
        idx_map = {item.item_id: idx for idx, item in enumerate(subset)}
        edges: List[PairwiseEdge] = []
        for (id_a, id_b), (p_ab, stage) in self._observed_edges.items():
            if id_a in idx_map and id_b in idx_map:
                safe_p = clip_prob(p_ab, self._epsilon)
                edges.append(
                    PairwiseEdge(
                        i=idx_map[id_a],
                        j=idx_map[id_b],
                        prob_i_before_j=safe_p,
                        log_odds=math.log(safe_p / (1.0 - safe_p)),
                        stage_used=stage,
                    )
                )
        analysis = hodge_rank(len(subset), edges)
        paired = sorted(
            zip(subset, analysis.scores),
            key=lambda x: x[1],
            reverse=True,
        )
        return [item for item, _ in paired]

    def _build_sort_plan(
        self,
        all_items: Sequence[SortItem],
        ordered_items: Sequence[SortItem],
        rtt_rounds: int,
        criterion: str,
    ) -> SortPlan:
        idx_map = {item.item_id: idx for idx, item in enumerate(all_items)}
        edges: List[PairwiseEdge] = []
        ambiguous_pairs: List[Tuple[str, str, float]] = []

        for (id_a, id_b), (p_ab, stage) in self._observed_edges.items():
            if id_a in idx_map and id_b in idx_map:
                safe_p = clip_prob(p_ab, self._epsilon)
                edges.append(
                    PairwiseEdge(
                        i=idx_map[id_a],
                        j=idx_map[id_b],
                        prob_i_before_j=safe_p,
                        log_odds=math.log(safe_p / (1.0 - safe_p)),
                        stage_used=stage,
                    )
                )
                if abs(safe_p - 0.5) < self._amb_margin:
                    ambiguous_pairs.append((id_a, id_b, safe_p))

        analysis = hodge_rank(len(all_items), edges)
        scores_dict = {
            all_items[i].item_id: analysis.scores[i] for i in range(len(all_items))
        }
        # 高 Curl エッジも確認対象に追加
        seen_amb = {(a, b) for a, b, _ in ambiguous_pairs}
        for i, j, _ in analysis.high_curl_edges:
            if analysis.curl_ratio > 0.15:
                id_a, id_b = all_items[i].item_id, all_items[j].item_id
                if (id_a, id_b) not in seen_amb and (id_b, id_a) not in seen_amb:
                    ambiguous_pairs.append((id_a, id_b, self._get_cached_prob(id_a, id_b)))
                    seen_amb.add((id_a, id_b))

        return SortPlan(
            ordered_ids=[item.item_id for item in ordered_items],
            scores=scores_dict,
            curl_ratio=analysis.curl_ratio,
            ambiguous_pairs=ambiguous_pairs[:10],
            api_calls=self._api_calls,
            rtt_rounds=rtt_rounds,
            stage2_escalations=self._stage2_escalations,
            total_latency_ms=self._total_latency_ms,
            total_input_tokens=self._total_input_tokens,
            total_output_tokens=self._total_output_tokens,
            criterion_summary=criterion,
        )

    @staticmethod
    def _format_anchors(anchor_examples: Sequence[Tuple[str, bool]]) -> str:
        if not anchor_examples:
            return ""
        lines = [
            f"- {q} -> {'YES' if ans else 'NO'}"
            for q, ans in anchor_examples[:5]
        ]
        return "User Criterion Examples:\n" + "\n".join(lines) + "\n"

    @staticmethod
    def _extract_noul(ans: Dict[str, Any]) -> float:
        for key in ("noul", "probability", "confidence"):
            if key in ans and ans[key] is not None:
                return float(ans[key])
        return 0.5
