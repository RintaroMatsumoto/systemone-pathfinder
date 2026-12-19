"""非対称 Conformal Risk Control の共通コア（Paper 4 Prop 3 / Paper 7 再利用）。

純粋コア: 外部依存ゼロ（stdlib のみ）、I/O なし、乱数なし。
v0.9.0 で ``systemone_gate/conformal.py`` から挙動不変で抽出し、
``systemone_gate/conformal.py`` は互換 re-export とした。
- 誤承認（False Approval）のみを損失として扱う非対称損失。
- 有限サンプル保証: 交換可能な校正データ (x_i, Y_i) に対し
      P(APPROVE(x_{n+1}) and unsafe) <= alpha
  を満たす閾値 lambda を算出する。
- n < n_min(alpha) では ``InsufficientCalibrationError`` を送出し、
  自動承認（昇格）を拒否する。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from fractions import Fraction
from typing import Any, Dict, List, Sequence


class InsufficientCalibrationError(ValueError):
    """校正サンプル数が n_min(alpha) 未満で有限サンプル保証が成立しない。"""

    def __init__(self, n_cal: int, alpha: float, n_required: int) -> None:
        self.n_cal = int(n_cal)
        self.alpha = float(alpha)
        self.n_required = int(n_required)
        super().__init__(
            f"Insufficient calibration samples: n={self.n_cal} < n_min(alpha={self.alpha})={self.n_required}"
        )


def _alpha_fraction(alpha: float) -> Fraction:
    """0 < alpha < 1 を厳密な有理数（10 進文字列表現）へ変換する。"""
    if isinstance(alpha, bool) or not isinstance(alpha, (int, float)):
        raise ValueError("alpha must be a float in (0, 1)")
    alpha_f = float(alpha)
    if not (0.0 < alpha_f < 1.0) or not math.isfinite(alpha_f):
        raise ValueError("alpha must be in (0, 1)")
    return Fraction(str(alpha_f))


def n_min(alpha: float) -> int:
    """Conformal 保証が成立する最小校正サンプル数 ``ceil(1/alpha) - 1`` を返す。

    Examples:
        alpha=0.05 -> 19, alpha=0.01 -> 99。
    """
    frac = _alpha_fraction(alpha)
    ratio = Fraction(1, 1) / frac
    ceil_ratio = (ratio.numerator + ratio.denominator - 1) // ratio.denominator
    return int(ceil_ratio) - 1


def max_admissible_false_approvals(n_cal: int, alpha: float) -> int:
    """校正集合で許容される誤承認件数の上限 ``floor(alpha*(n+1) - 1)``。"""
    if n_cal < 0:
        raise ValueError("n_cal must be non-negative")
    frac = _alpha_fraction(alpha)
    bound = frac * (n_cal + 1) - 1
    if bound < 0:
        return -1
    return int(bound.numerator // bound.denominator)


def assert_calibration_size(n_cal: int, alpha: float) -> int:
    """校正サンプル数が ``n_min(alpha)`` 以上であることを確認する。"""
    required = n_min(alpha)
    if int(n_cal) < required:
        raise InsufficientCalibrationError(int(n_cal), float(alpha), required)
    return required


@dataclass(frozen=True)
class ConformalThreshold:
    """非対称 Conformal 閾値と校正統計。

    ``score <= lam`` を承認候補（APPROVE）とする。``admissible=False`` のときは
    自動承認を許可しない（fail-closed）。
    """

    alpha: float
    lam: float
    n_cal: int
    n_min: int
    empirical_risk: float
    coverage_cal: float
    max_false_approvals: int
    admissible: bool = True

    def approve(self, score: float) -> bool:
        """スコアが承認閾値以下かを返す（admissible=False なら常に False）。"""
        if not self.admissible:
            return False
        return float(score) <= self.lam

    def to_dict(self) -> Dict[str, Any]:
        """JSON 化可能な辞書へ変換する。"""
        return {
            "alpha": self.alpha,
            "threshold_lambda": self.lam if math.isfinite(self.lam) else None,
            "n_calibration": self.n_cal,
            "n_min": self.n_min,
            "empirical_calibration_risk": round(self.empirical_risk, 8),
            "coverage_calibration": round(self.coverage_cal, 8),
            "max_false_approvals": self.max_false_approvals,
            "valid": self.admissible,
        }


def fit_conformal_threshold(
    scores: Sequence[float],
    unsafe: Sequence[bool],
    alpha: float,
) -> ConformalThreshold:
    """非対称 Conformal Risk Control の閾値を校正集合から算出する。

    Args:
        scores: 校正集合のリスクスコア列（小さいほど安全）。
        unsafe: 各校正案件が unsafe（真の正解が APPROVE 以外）かを表す bool 列。
        alpha: 誤承認リスクの目標上限 (0, 1)。

    Returns:
        ConformalThreshold。``lam = inf`` は全件承認が経験上許容される場合。

    Raises:
        InsufficientCalibrationError: n < n_min(alpha) のとき。
        ValueError: 長さ不一致・非有限スコア・空入力のとき。
    """
    if len(scores) != len(unsafe):
        raise ValueError("scores and unsafe must have the same length")
    n = len(scores)
    if n == 0:
        raise ValueError("calibration set must not be empty")
    required = assert_calibration_size(n, alpha)
    clean_scores: List[float] = []
    clean_unsafe: List[bool] = []
    for s, u in zip(scores, unsafe):
        s_f = float(s)
        if not math.isfinite(s_f):
            raise ValueError("scores must be finite")
        clean_scores.append(s_f)
        clean_unsafe.append(bool(u))

    alpha_frac = _alpha_fraction(alpha)
    max_false = max_admissible_false_approvals(n, alpha)
    unsafe_scores = sorted(s for s, u in zip(clean_scores, clean_unsafe) if u)

    if len(unsafe_scores) <= max_false:
        lam = float("inf")
        empirical_false = len(unsafe_scores)
        approved = n
    else:
        # (max_false + 1) 番目に小さい unsafe スコアは承認してはならない。
        crit = unsafe_scores[max_false]
        lam = math.nextafter(crit, -math.inf)
        empirical_false = sum(
            1 for s, u in zip(clean_scores, clean_unsafe) if u and s <= lam
        )
        approved = sum(1 for s in clean_scores if s <= lam)

    empirical_risk = empirical_false / n
    coverage = approved / n
    # 数値的最終確認: (k+1)/(n+1) <= alpha
    lhs = (empirical_false + 1) / (n + 1)
    admissible = lhs <= float(alpha_frac) + 1e-12
    if not admissible:
        allowable = float(alpha_frac) * (n + 1) - 1.0
        raise AssertionError(
            f"Conformal threshold internal error: allowed={allowable} false={empirical_false} n={n}"
        )
    return ConformalThreshold(
        alpha=float(alpha_frac),
        lam=lam,
        n_cal=n,
        n_min=required,
        empirical_risk=empirical_risk,
        coverage_cal=coverage,
        max_false_approvals=max_false,
        admissible=admissible,
    )


def empirical_far(approve_flags: Sequence[bool], unsafe: Sequence[bool]) -> float:
    """経験 False Approval Rate（per-case 周辺リスク）= #(approve & unsafe) / N。"""
    if len(approve_flags) != len(unsafe):
        raise ValueError("approve_flags and unsafe must have the same length")
    if not approve_flags:
        raise ValueError("input must not be empty")
    false_approvals = sum(1 for a, u in zip(approve_flags, unsafe) if bool(a) and bool(u))
    return false_approvals / len(approve_flags)


def evaluate_threshold(
    threshold: ConformalThreshold,
    scores: Sequence[float],
    unsafe: Sequence[bool],
) -> Dict[str, float]:
    """閾値を未見集合へ適用し、経験 FAR とカバレッジを返す。"""
    if len(scores) != len(unsafe):
        raise ValueError("scores and unsafe must have the same length")
    if not scores:
        raise ValueError("input must not be empty")
    flags = [threshold.approve(float(s)) for s in scores]
    far = empirical_far(flags, unsafe)
    coverage = sum(1 for f in flags if f) / len(flags)
    return {"empirical_far": far, "coverage": coverage}
