"""情報利得最大化を用いたアキネーター型・能動意図特定モジュール。

注意:
    逐次ベイズ更新は質問間の条件付き独立性（Naive Bayes 仮定:
    P(a_1, ..., a_t | h) = prod_s P(a_s | h)）を仮定する。
    互いに強い相関や言い換え関係にある質問候補を混在させると証拠が重複計上されるため、
    独立性の高い識別質問集合を設計することが前提となる。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Sequence, Tuple

from .calibration import clip_prob
from .client import DecisionClient


@dataclass(frozen=True)
class Hypothesis:
    """候補仮説（例：想定原因・対象ドキュメント）。"""

    hyp_id: str
    description: str


@dataclass(frozen=True)
class AkinatorStep:
    """質問選択とベイズ更新 1 ステップの記録。"""

    step: int
    question: str
    expected_info_gain: float
    answer_yes: bool
    top_hypothesis_id: str
    top_posterior: float


@dataclass
class AkinatorResult:
    """アキネーター型探索の結果。"""

    identified_id: str
    confidence: float
    questions_asked: int
    total_latency_ms: float
    converged: bool = False
    trace: List[AkinatorStep] = field(default_factory=list)


class AkinatorSearcher:
    """情報利得（エントロピー削減量）最大の質問を動的に選ぶ探索器。"""

    def __init__(
        self,
        client: DecisionClient,
        stop_confidence: float = 0.85,
        prob_epsilon: float = 1e-6,
    ) -> None:
        self._client = client
        self._stop_conf = stop_confidence
        self._epsilon = prob_epsilon

    def build_likelihood_matrix(
        self,
        hypotheses: Sequence[Hypothesis],
        candidate_questions: Sequence[str],
    ) -> Tuple[Dict[str, Dict[str, float]], float]:
        """各仮説のもとで各質問が YES になる確率行列 P(q=yes|h) をバッチ推定する。

        Returns:
            (matrix[q][h_id] = prob, total_latency_ms)
        """
        matrix: Dict[str, Dict[str, float]] = {q: {} for q in candidate_questions}
        total_lat = 0.0

        for hyp in hypotheses:
            state = f"Hypothesis: {hyp.hyp_id}\nDetails: {hyp.description}"
            questions = {
                f"q_{i}": {
                    "type": "noul",
                    "instructions": f"If the Hypothesis is true, would the answer to '{q}' be YES?",
                }
                for i, q in enumerate(candidate_questions)
            }
            resp = self._client.decide(state=state, questions=questions)
            total_lat += resp.latency_ms
            for i, q in enumerate(candidate_questions):
                ans = resp.answers.get(f"q_{i}", {})
                val = self._extract_noul(ans)
                matrix[q][hyp.hyp_id] = clip_prob(val, self._epsilon)

        return matrix, total_lat

    def run(
        self,
        hypotheses: Sequence[Hypothesis],
        candidate_questions: Sequence[str],
        oracle_fn: Callable[[str], bool],
        max_questions: int = 8,
    ) -> AkinatorResult:
        """情報利得最大の質問を逐次選択し、oracle_fn の回答で事後分布を更新する。"""
        if not hypotheses:
            raise ValueError("hypotheses must not be empty")

        matrix, total_lat = self.build_likelihood_matrix(hypotheses, candidate_questions)
        n = len(hypotheses)
        posterior: Dict[str, float] = {h.hyp_id: 1.0 / n for h in hypotheses}
        asked: set[str] = set()
        trace: List[AkinatorStep] = []
        converged = False

        for step_num in range(1, max_questions + 1):
            remaining = [q for q in candidate_questions if q not in asked]
            if not remaining:
                break

            best_q, best_ig = self._select_max_ig_question(posterior, remaining, matrix)
            asked.add(best_q)
            ans_yes = oracle_fn(best_q)

            # ベイズ更新（質問間の条件付き独立仮定）
            updated: Dict[str, float] = {}
            for h_id, p_h in posterior.items():
                p_yes = matrix[best_q][h_id]
                lik = p_yes if ans_yes else (1.0 - p_yes)
                updated[h_id] = p_h * clip_prob(lik, self._epsilon)
            norm = sum(updated.values())
            posterior = {k: v / norm for k, v in updated.items()}

            top_id = max(posterior, key=lambda k: posterior[k])
            top_p = posterior[top_id]
            trace.append(
                AkinatorStep(
                    step=step_num,
                    question=best_q,
                    expected_info_gain=best_ig,
                    answer_yes=ans_yes,
                    top_hypothesis_id=top_id,
                    top_posterior=top_p,
                )
            )
            if top_p >= self._stop_conf:
                converged = True
                break

        top_id = max(posterior, key=lambda k: posterior[k])
        return AkinatorResult(
            identified_id=top_id,
            confidence=posterior[top_id],
            questions_asked=len(trace),
            total_latency_ms=total_lat,
            converged=converged,
            trace=trace,
        )

    def _select_max_ig_question(
        self,
        posterior: Dict[str, float],
        questions: Sequence[str],
        matrix: Dict[str, Dict[str, float]],
    ) -> Tuple[str, float]:
        """期待エントロピー削減量（情報利得）が最大の質問を選ぶ。"""
        base_entropy = self._entropy(list(posterior.values()))
        best_q = questions[0]
        best_ig = -1.0

        for q in questions:
            raw_yes = [posterior[h] * matrix[q][h] for h in posterior]
            raw_no = [posterior[h] * (1.0 - matrix[q][h]) for h in posterior]
            sum_yes = sum(raw_yes)
            sum_no = sum(raw_no)
            total = sum_yes + sum_no
            if total <= 0.0:
                continue

            p_yes_total = sum_yes / total
            p_no_total = sum_no / total

            # 各条件付き分布の和を厳密に 1.0 へ正規化してからエントロピーを算出する
            cond_entropy = 0.0
            if sum_yes > 1e-15:
                post_yes = [v / sum_yes for v in raw_yes]
                cond_entropy += p_yes_total * self._entropy(post_yes)
            if sum_no > 1e-15:
                post_no = [v / sum_no for v in raw_no]
                cond_entropy += p_no_total * self._entropy(post_no)

            ig = max(0.0, base_entropy - cond_entropy)
            if ig > best_ig:
                best_ig = ig
                best_q = q

        return best_q, best_ig

    @staticmethod
    def _entropy(probs: Sequence[float]) -> float:
        """シャノンエントロピー H(P) をビット単位で計算する。"""
        return -sum(p * math.log2(p) for p in probs if p > 1e-12)

    @staticmethod
    def _extract_noul(ans: Dict[str, object]) -> float:
        for key in ("noul", "probability", "confidence"):
            if key in ans and ans[key] is not None:
                return float(ans[key])  # type: ignore[arg-type]
        return 0.5
