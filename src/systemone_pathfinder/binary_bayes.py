"""ノイズ耐性のある確率的ベイズ二分探索モジュール（Burnashev-Zigangirov / Horstein 型）。

数理的修正点:
1. 決定論的オラクルへの同一ピボット重複問い合わせ（証拠の二重計上）を禁止。
2. 1点 (here) と区間 (before / after) の測度次元不一致を解消するため、
   - 直接一致判定 `is_here` (noul) による即時特定と、
   - 二値方向比較 `direction` (`before` vs `after`) に対する Burnashev-Zigangirov 更新
   を 1 リクエスト並列評価で明確に分離した。
   （後方互換として、モック等が 3 値 choice `before/here/after` のみ返す場合も正規化変換で扱う。）
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Literal, Sequence, Set, Tuple

from .calibration import clip_prob
from .client import DecisionClient

logger = logging.getLogger(__name__)

BinarySearchMode = Literal["point", "transition"]


@dataclass(frozen=True)
class BinarySearchStep:
    """ベイズ二分探索 1 ステップの記録。"""

    step: int
    pivot_index: int
    pivot_label: str
    probs: Tuple[float, float, float]  # (p_before, p_here, p_after)
    max_posterior: float
    map_index: int
    latency_ms: float
    direct_hit: bool = False


@dataclass
class BinarySearchResult:
    """ベイズ二分探索の結果。"""

    query: str
    best_index: int
    best_label: str
    confidence: float
    steps: int
    total_latency_ms: float
    stopped_by_direct_hit: bool = False
    trace: List[BinarySearchStep] = field(default_factory=list)


class ProbabilisticBinarySearch:
    """全順序データに対する Burnashev-Zigangirov 型ベイズ二分探索。

    ノイズ率 eta < 0.5 の二値比較オラクルに対し、重複評価なしで O(log N) 収束する。
    """

    def __init__(
        self,
        client: DecisionClient,
        error_floor: float = 0.08,
        stop_confidence: float = 0.80,
        direct_hit_threshold: float = 0.80,
        max_steps: int = 16,
        prob_epsilon: float = 1e-6,
        mode: BinarySearchMode = "point",
        reprobe_votes: int = 1,
        symmetric_confirm: bool = False,
    ) -> None:
        if not 0.0 < error_floor < 0.5:
            raise ValueError("error_floor must be in (0, 0.5)")
        if not 0.5 <= direct_hit_threshold <= 1.0:
            raise ValueError("direct_hit_threshold must be in [0.5, 1.0]")
        if mode not in ("point", "transition"):
            raise ValueError(f"Unsupported mode: {mode!r}. Choose 'point' or 'transition'.")
        if int(reprobe_votes) < 1:
            raise ValueError("reprobe_votes must be >= 1")
        self._client = client
        self._eta = error_floor
        self._stop_conf = stop_confidence
        self._direct_hit_thresh = direct_hit_threshold
        self._max_steps = max_steps
        self._epsilon = prob_epsilon
        self._mode: BinarySearchMode = mode
        self._reprobe_votes = int(reprobe_votes)
        self._symmetric_confirm = bool(symmetric_confirm)

    def search(
        self,
        query: str,
        items: Sequence[str],
        labels: Sequence[str] | None = None,
        *,
        reprobe_votes: int | None = None,
        symmetric_confirm: bool | None = None,
    ) -> BinarySearchResult:
        """順序付きアイテム列からクエリに該当する位置を O(log N) で特定する。

        Args:
            query: 探索したい事象や条件の説明。
            items: 時系列・番号順に並んだテキスト要素列。
            labels: 各要素の短いラベル（未指定時は index 文字列）。

        Returns:
            BinarySearchResult オブジェクト。
        """
        effective_votes = self._reprobe_votes if reprobe_votes is None else int(reprobe_votes)
        if effective_votes < 1:
            raise ValueError("reprobe_votes must be >= 1")
        effective_symmetric = (
            self._symmetric_confirm if symmetric_confirm is None else bool(symmetric_confirm)
        )
        n = len(items)
        if n == 0:
            raise ValueError("items must not be empty")
        item_labels = list(labels) if labels is not None else [f"idx_{i}" for i in range(n)]

        if n == 1:
            return BinarySearchResult(
                query=query,
                best_index=0,
                best_label=item_labels[0],
                confidence=1.0,
                steps=0,
                total_latency_ms=0.0,
            )

        posterior = [1.0 / n] * n
        queried: Set[int] = set()
        here_scores: Dict[int, float] = {}
        trace: List[BinarySearchStep] = []
        total_lat = 0.0
        stopped_direct = False

        for step_num in range(1, min(self._max_steps, n) + 1):
            if self._mode == "transition":
                pivot = self._select_transition_pivot(posterior, queried)
            else:
                pivot = self._select_unqueried_median(posterior, queried)
            if pivot is None:
                break
            queried.add(pivot)

            state = (
                f"Target Query: {query}\n"
                f"Ordered Sequence Position: {pivot + 1} of {n} ({item_labels[pivot]})\n"
                f"Observation at Position:\n{items[pivot][:2500]}"
            )

            if self._mode == "transition":
                post_question = {
                    "type": "noul",
                    "instructions": (
                        "Does this observation ALREADY exhibit the post-transition target condition "
                        "described in the Target Query (i.e., the change occurred AT OR BEFORE this position)?"
                    ),
                }
                if effective_votes == 1 and not effective_symmetric:
                    # 完全後方互換パス: 従来と同一の 1 回呼び出し・同一集計
                    questions = {"post_transition": post_question}
                    resp = self._client.decide(state=state, questions=questions)
                    total_lat += resp.latency_ms
                    p_post_raw = self._parse_noul_only(resp.answers, "post_transition")
                    step_latency_ms = resp.latency_ms
                else:
                    p_post_raw, step_latency_ms = self._probe_transition_robust(
                        state=state,
                        votes=effective_votes,
                        symmetric_confirm=effective_symmetric,
                        post_question=post_question,
                    )
                    total_lat += step_latency_ms
                q_post = clip_prob(p_post_raw, self._eta)
                q_pre = 1.0 - q_post

                # 真の初回変化点 i* <= pivot なら pivot は既に変化後 (post)、i* > pivot なら変化前 (pre)
                updated = [
                    posterior[i] * (q_post if i <= pivot else q_pre)
                    for i in range(n)
                ]
                norm = sum(updated)
                if norm > 0.0:
                    posterior = [v / norm for v in updated]

                map_idx = max(range(n), key=lambda idx: posterior[idx])
                max_p = posterior[map_idx]
                trace.append(
                    BinarySearchStep(
                        step=step_num,
                        pivot_index=pivot,
                        pivot_label=item_labels[pivot],
                        probs=(q_post, 0.0, q_pre),
                        max_posterior=max_p,
                        map_index=map_idx,
                        latency_ms=step_latency_ms,
                        direct_hit=False,
                    )
                )
                if max_p >= self._stop_conf:
                    break
                continue

            point_questions: Dict[str, Any] = {
                "is_here": {
                    "type": "noul",
                    "instructions": (
                        "Does this exact position directly match or represent the Target Query?"
                    ),
                },
                "direction": {
                    "type": "choice",
                    "instructions": (
                        "If the Target Query is not at this exact position, "
                        "does it occur BEFORE (earlier index) or AFTER (later index)?"
                    ),
                    "criteria": {
                        "before": "The target event/section occurred BEFORE this position (earlier index).",
                        "after": "The target event/section occurred AFTER this position (later index).",
                    },
                },
            }
            resp = self._client.decide(state=state, questions=point_questions)
            total_lat += resp.latency_ms

            p_before, p_here, p_after = self._parse_response(resp.answers)
            here_scores[pivot] = p_here

            # 1) 直接一致判定: 単一点の直接確認は N に依存せず即座に確定できる
            if p_here >= self._direct_hit_thresh:
                # 直接確認された位置を事後分布上でも反映（ただし重複加算は行わない）
                rem_mass = max(1.0 - p_here, self._epsilon)
                others_sum = sum(posterior[i] for i in range(n) if i != pivot)
                if others_sum > 0.0:
                    posterior = [
                        p_here if i == pivot else posterior[i] * (rem_mass / others_sum)
                        for i in range(n)
                    ]
                else:
                    posterior = [1.0 if i == pivot else 0.0 for i in range(n)]

                trace.append(
                    BinarySearchStep(
                        step=step_num,
                        pivot_index=pivot,
                        pivot_label=item_labels[pivot],
                        probs=(p_before, p_here, p_after),
                        max_posterior=posterior[pivot],
                        map_index=pivot,
                        latency_ms=resp.latency_ms,
                        direct_hit=True,
                    )
                )
                stopped_direct = True
                break

            # 2) 二値方向比較による Burnashev-Zigangirov 更新
            #    左右の条件付き確率を正規化し、チャネル誤り率の下限 eta でクリップする。
            lr_sum = p_before + p_after
            q_left = clip_prob(p_before / lr_sum, self._eta) if lr_sum > 0.0 else 0.5
            q_right = 1.0 - q_left
            # 位置 pivot 自体は直接一致しなかったため、here 確率に応じて減衰させる
            q_here = min(max(p_here, self._epsilon), self._eta)

            updated_probs: List[float] = []
            for i in range(n):
                if i < pivot:
                    updated_probs.append(posterior[i] * q_left)
                elif i == pivot:
                    updated_probs.append(posterior[i] * q_here)
                else:
                    updated_probs.append(posterior[i] * q_right)

            norm = sum(updated_probs)
            if norm > 0.0:
                posterior = [v / norm for v in updated_probs]

            map_idx = max(range(n), key=lambda idx: posterior[idx])
            max_p = posterior[map_idx]
            trace.append(
                BinarySearchStep(
                    step=step_num,
                    pivot_index=pivot,
                    pivot_label=item_labels[pivot],
                    probs=(p_before, p_here, p_after),
                    max_posterior=max_p,
                    map_index=map_idx,
                    latency_ms=resp.latency_ms,
                    direct_hit=False,
                )
            )
            if max_p >= self._stop_conf:
                break

        best_idx = max(range(n), key=lambda idx: posterior[idx])
        return BinarySearchResult(
            query=query,
            best_index=best_idx,
            best_label=item_labels[best_idx],
            confidence=posterior[best_idx],
            steps=len(trace),
            total_latency_ms=total_lat,
            stopped_by_direct_hit=stopped_direct,
            trace=trace,
        )

    def _parse_response(self, answers: Dict[str, Dict[str, Any]]) -> Tuple[float, float, float]:
        """System One レスポンスから (p_before, p_here, p_after) を安全に抽出する。"""
        dir_ans = answers.get("direction", {})
        raw_probs = dir_ans.get("probabilities", {})
        p_before = clip_prob(float(raw_probs.get("before", 0.5)), self._epsilon)
        p_after = clip_prob(float(raw_probs.get("after", 0.5)), self._epsilon)

        # 優先: 独立 noul 質問 is_here、フォールバック: 3値 choice 内の here
        here_ans = answers.get("is_here", {})
        p_here_raw: float | None = None
        for key in ("noul", "probability", "confidence"):
            if key in here_ans and here_ans[key] is not None:
                p_here_raw = float(here_ans[key])
                break
        if p_here_raw is None and "here" in raw_probs:
            p_here_raw = float(raw_probs["here"])
        p_here = clip_prob(p_here_raw if p_here_raw is not None else self._epsilon, self._epsilon)
        return p_before, p_here, p_after

    def _parse_noul_only(self, answers: Dict[str, Dict[str, Any]], key_name: str) -> float:
        """transition モード用の単一 noul 確率を安全に抽出する。"""
        ans = answers.get(key_name, {})
        for k in ("noul", "probability", "confidence"):
            if k in ans and ans[k] is not None:
                return clip_prob(float(ans[k]), self._epsilon)
        return 0.5

    @staticmethod
    def _has_noul_answer(answers: Dict[str, Dict[str, Any]], key_name: str) -> bool:
        """指定キーの回答に noul 確率フィールドが存在するか。"""
        ans = answers.get(key_name)
        if not isinstance(ans, dict):
            return False
        return any(k in ans and ans[k] is not None for k in ("noul", "probability", "confidence"))

    def _probe_transition_robust(
        self,
        *,
        state: str,
        votes: int,
        symmetric_confirm: bool,
        post_question: Dict[str, Any],
    ) -> Tuple[float, float]:
        """transition 用の多数決再確認＋任意の反転（pre）対称確認。

        ``votes`` 回の noul 確率の中央値を返す。``symmetric_confirm=True`` では同じ
        1 リクエスト内で逆方向の pre_transition 質問も行い、論理和が 1 から大きく
        矛盾する場合は追加で 1 回再確認する。モデルが質問文を区別せず同一値を返した
        場合は反転回答を無情報として主回答を採用する。
        """
        pre_question = {
            "type": "noul",
            "instructions": (
                "Does this observation STILL exhibit the pre-transition condition "
                "(i.e., the change has NOT occurred at or before this position)?"
            ),
        }
        estimates: List[float] = []
        total_latency = 0.0
        conflict = False

        for _ in range(votes):
            if symmetric_confirm:
                questions: Dict[str, Any] = {
                    "post_transition": post_question,
                    "pre_transition": pre_question,
                }
            else:
                questions = {"post_transition": post_question}
            resp = self._client.decide(state=state, questions=questions)
            total_latency += resp.latency_ms
            p_post = self._parse_noul_only(resp.answers, "post_transition")
            est = p_post
            if symmetric_confirm and self._has_noul_answer(resp.answers, "pre_transition"):
                p_pre = self._parse_noul_only(resp.answers, "pre_transition")
                if abs(p_pre - p_post) >= 1e-9:
                    est = 0.5 * (p_post + (1.0 - p_pre))
                    if abs(p_post - (1.0 - p_pre)) > 0.25:
                        conflict = True
            estimates.append(min(1.0, max(0.0, est)))

        if symmetric_confirm and conflict:
            # 矛盾時の追加再確認（1 回・全試行コールに算入）
            resp = self._client.decide(
                state=state,
                questions={"post_transition": post_question, "pre_transition": pre_question},
            )
            total_latency += resp.latency_ms
            p_post = self._parse_noul_only(resp.answers, "post_transition")
            est = p_post
            if self._has_noul_answer(resp.answers, "pre_transition"):
                p_pre = self._parse_noul_only(resp.answers, "pre_transition")
                if abs(p_pre - p_post) >= 1e-9:
                    est = 0.5 * (p_post + (1.0 - p_pre))
            estimates.append(min(1.0, max(0.0, est)))

        ordered = sorted(estimates)
        mid = len(ordered) // 2
        median = (
            ordered[mid]
            if len(ordered) % 2 == 1
            else 0.5 * (ordered[mid - 1] + ordered[mid])
        )
        return median, total_latency

    @staticmethod
    def _select_transition_pivot(probs: Sequence[float], queried: Set[int]) -> int | None:
        """transition モード: 累積確率 P(i* <= p) が 0.5 に最も近い未評価ピボット p < n-1 を返す。"""
        n = len(probs)
        best_idx: int | None = None
        best_dist = float("inf")
        acc = 0.0
        for idx in range(n - 1):
            acc += probs[idx]
            if idx in queried:
                continue
            dist = abs(acc - 0.5)
            if dist < best_dist:
                best_dist = dist
                best_idx = idx
        return best_idx

    @staticmethod
    def _select_unqueried_median(probs: Sequence[float], queried: Set[int]) -> int | None:
        """未評価インデックス上の条件付き分布において累積確率 0.5 となる加重中央値を返す。"""
        unqueried_mass = sum(p for idx, p in enumerate(probs) if idx not in queried)
        if unqueried_mass <= 0.0:
            remaining = [idx for idx in range(len(probs)) if idx not in queried]
            return remaining[len(remaining) // 2] if remaining else None

        target = 0.5 * unqueried_mass
        acc = 0.0
        last_valid: int | None = None
        for idx, p in enumerate(probs):
            if idx in queried:
                continue
            last_valid = idx
            acc += p
            if acc >= target:
                return idx
        return last_valid
