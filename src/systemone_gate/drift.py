"""ドリフト監視（Beta-Density SPRT / Bernoulli SPRT）と変化点特定（transition Bisect）。

Paper 4 Prop 5 / §2.5 の実装。純粋コアであり、I/O は持たない。
既存の ``systemone_pathfinder.sprt.SPRTMonitor`` と
``systemone_pathfinder.binary_bayes.ProbabilisticBinarySearch`` を再利用する。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional, Sequence

from systemone_pathfinder.binary_bayes import BinarySearchResult, ProbabilisticBinarySearch
from systemone_pathfinder.client import DecisionClient, SystemOneResponse
from systemone_pathfinder.sprt import SPRTMonitor, SPRTStatus

OracleAnswers = Callable[[str, Dict[str, Dict[str, Any]]], Dict[str, Dict[str, Any]]]


def conformal_p_value(score: float, cal_scores: Sequence[float]) -> float:
    """置換型 conformal p 値 ``(1 + #{i: cal_i >= score}) / (n + 1)`` を返す。"""
    if not cal_scores:
        raise ValueError("cal_scores must not be empty")
    n = len(cal_scores)
    ge = sum(1 for c in cal_scores if float(c) >= float(score))
    return (1.0 + ge) / (n + 1.0)


@dataclass(frozen=True)
class DriftSignal:
    """監査ストリーム 1 ステップ分の SPRT 判定結果。"""

    alarm: bool
    trigger: str
    beta_status: str
    beta_llr: float
    beta_upper: float
    beta_lower: float
    bernoulli_status: str
    bernoulli_llr: float
    bernoulli_upper: float
    bernoulli_lower: float
    steps: int

    def to_dict(self) -> Dict[str, Any]:
        """JSON 化可能な辞書へ変換する。"""
        return {
            "alarm": self.alarm,
            "trigger": self.trigger,
            "beta_sprt_status": self.beta_status,
            "beta_llr": round(self.beta_llr, 6),
            "beta_upper_bound": round(self.beta_upper, 6),
            "beta_lower_bound": round(self.beta_lower, 6),
            "bernoulli_status": self.bernoulli_status,
            "bernoulli_llr": round(self.bernoulli_llr, 6),
            "bernoulli_upper_bound": round(self.bernoulli_upper, 6),
            "bernoulli_lower_bound": round(self.bernoulli_lower, 6),
            "steps": self.steps,
        }


class AuditDriftMonitor:
    """抜き打ち監査ストリーム用の 2 系統 SPRT モニタ。

    - Beta-Density 主モニタ: 監査案件の conformal p 値 p_t を z_t = 1 - p_t に変換し、
      H0: z ~ Beta(1,1)（平均 theta0=0.5, 集中度 kappa=2.0） vs
      H1: 平均 theta1=0.75 の右シフトを検定する。
    - Bernoulli 副モニタ: 監査で確認された unsafe 誤承認イベント x_t in {0,1} に対し、
      H0: theta0=alpha_target vs H1: theta1 を検定する。
    """

    def __init__(
        self,
        alpha_sprt: float = 0.01,
        beta_sprt: float = 0.10,
        beta_theta0: float = 0.50,
        beta_theta1: float = 0.75,
        concentration: float = 2.0,
        bernoulli_theta0: float = 0.05,
        bernoulli_theta1: float = 0.10,
        binarize_threshold: float = 0.5,
    ) -> None:
        self._beta_monitor = SPRTMonitor(
            theta0=beta_theta0,
            theta1=beta_theta1,
            alpha=alpha_sprt,
            beta=beta_sprt,
            mode="beta_density",
            concentration=concentration,
        )
        self._bern_monitor = SPRTMonitor(
            theta0=bernoulli_theta0,
            theta1=bernoulli_theta1,
            alpha=alpha_sprt,
            beta=beta_sprt,
            mode="bernoulli",
            binarize_threshold=binarize_threshold,
        )
        self._steps = 0

    @classmethod
    def for_far_alpha(
        cls,
        alpha: float,
        *,
        alpha_sprt: float = 0.01,
        beta_sprt: float = 0.10,
    ) -> "AuditDriftMonitor":
        """対象 FAR 上限 alpha に合わせた Bernoulli 仮説設定でモニタを生成する。"""
        theta0 = float(alpha)
        theta1 = min(max(2.0 * float(alpha), float(alpha) + 0.05), 0.5 - 1e-6)
        return cls(
            alpha_sprt=alpha_sprt,
            beta_sprt=beta_sprt,
            bernoulli_theta0=theta0,
            bernoulli_theta1=theta1,
        )

    @property
    def steps(self) -> int:
        """これまでに処理した更新ステップ数。"""
        return self._steps

    def reset(self) -> None:
        """累積 LLR と履歴をリセットする。"""
        self._beta_monitor.reset()
        self._bern_monitor.reset()
        self._steps = 0

    def update(
        self,
        *,
        conformal_p: Optional[float] = None,
        unsafe_event: Optional[bool] = None,
    ) -> DriftSignal:
        """監査観測を 1 件分（または部分系）更新し、警報状態を返す。"""
        if conformal_p is None and unsafe_event is None:
            raise ValueError("at least one of conformal_p or unsafe_event is required")
        if conformal_p is not None:
            p = min(max(float(conformal_p), 1e-6), 1.0 - 1e-6)
            self._beta_monitor.update(1.0 - p)
        if unsafe_event is not None:
            self._bern_monitor.update(1.0 if bool(unsafe_event) else 0.0)
        self._steps += 1

        beta_status_raw = self._beta_monitor.history[-1].status if self._beta_monitor.history else SPRTStatus.CONTINUE
        bern_status_raw = self._bern_monitor.history[-1].status if self._bern_monitor.history else SPRTStatus.CONTINUE

        trigger = ""
        if bern_status_raw == SPRTStatus.ACCEPT_H1:
            trigger = "bernoulli_sprt_h1"
        elif beta_status_raw == SPRTStatus.ACCEPT_H1:
            trigger = "beta_sprt_h1"

        return DriftSignal(
            alarm=bool(trigger),
            trigger=trigger,
            beta_status=beta_status_raw.value,
            beta_llr=self._beta_monitor.cumulative_llr,
            beta_upper=self._beta_monitor.upper_bound,
            beta_lower=self._beta_monitor.lower_bound,
            bernoulli_status=bern_status_raw.value,
            bernoulli_llr=self._bern_monitor.cumulative_llr,
            bernoulli_upper=self._bern_monitor.upper_bound,
            bernoulli_lower=self._bern_monitor.lower_bound,
            steps=self._steps,
        )


class _OracleDecisionClient:
    """``oracle_fn(state, questions)`` を DecisionClient として扱う純粋アダプタ。"""

    def __init__(self, oracle_fn: OracleAnswers) -> None:
        self._oracle_fn = oracle_fn

    def decide(self, state: Any, questions: Dict[str, Dict[str, Any]]) -> SystemOneResponse:
        """オラクル応答を SystemOneResponse へ包む。"""
        if not isinstance(state, str):
            state = str(state)
        answers = self._oracle_fn(state, questions)
        return SystemOneResponse(answers=answers, latency_ms=0.0)


def localize_transition(
    query: str,
    items: Sequence[str],
    labels: Optional[Sequence[str]] = None,
    *,
    client: Optional[DecisionClient] = None,
    oracle_fn: Optional[OracleAnswers] = None,
    error_floor: float = 0.08,
    stop_confidence: float = 0.80,
    direct_hit_threshold: float = 0.80,
    max_steps: int = 16,
    prob_epsilon: float = 1e-6,
) -> BinarySearchResult:
    """変化点ストリームに ``transition`` Bisect を適用するラッパ。"""
    if client is None:
        if oracle_fn is None:
            raise ValueError("either client or oracle_fn is required")
        client = _OracleDecisionClient(oracle_fn)  # type: ignore[assignment]
    searcher = ProbabilisticBinarySearch(
        client=client,
        error_floor=error_floor,
        stop_confidence=stop_confidence,
        direct_hit_threshold=direct_hit_threshold,
        max_steps=max_steps,
        prob_epsilon=prob_epsilon,
        mode="transition",
    )
    return searcher.search(query, list(items), list(labels) if labels is not None else None)
