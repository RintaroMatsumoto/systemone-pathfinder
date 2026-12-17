"""成熟度ライフサイクル ``L0–L3`` と自動降格（Paper 4 §3.5 / §6.5）。

純粋コア: 外部依存ゼロ（stdlib のみ）、I/O なし。時刻は呼び出し側が注入する。
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Any, Dict, Optional, Tuple

from .conformal import ConformalThreshold, n_min


class MaturityTransitionError(ValueError):
    """許可されない成熟度遷移・条件未達を表す。"""


class MaturityLevel(str, Enum):
    """成熟度レベル。"""

    L0_INITIAL = "L0"
    L1_SHADOW = "L1"
    L2_LIMITED_AUTO = "L2"
    L3_BOUNDED_AUTONOMOUS = "L3"


LEVEL_ORDER = {
    MaturityLevel.L0_INITIAL: 0,
    MaturityLevel.L1_SHADOW: 1,
    MaturityLevel.L2_LIMITED_AUTO: 2,
    MaturityLevel.L3_BOUNDED_AUTONOMOUS: 3,
}

_LEVEL_ALIASES = {
    "L0": MaturityLevel.L0_INITIAL,
    "L0_INITIAL": MaturityLevel.L0_INITIAL,
    "L0_LOW": MaturityLevel.L0_INITIAL,
    "L1": MaturityLevel.L1_SHADOW,
    "L1_SHADOW": MaturityLevel.L1_SHADOW,
    "L2": MaturityLevel.L2_LIMITED_AUTO,
    "L2_LIMITED_AUTO": MaturityLevel.L2_LIMITED_AUTO,
    "L3": MaturityLevel.L3_BOUNDED_AUTONOMOUS,
    "L3_BOUNDED_AUTONOMOUS": MaturityLevel.L3_BOUNDED_AUTONOMOUS,
}


def parse_maturity_level(value: Any) -> MaturityLevel:
    """文字列・列挙型から MaturityLevel を解決する。"""
    if isinstance(value, MaturityLevel):
        return value
    key = str(value or "").strip().upper()
    if key in _LEVEL_ALIASES:
        return _LEVEL_ALIASES[key]
    raise ValueError(f"Unknown maturity level: {value!r}")


@dataclass(frozen=True)
class MaturityScope:
    """権限の適用スコープ。昇格・降格はスコープ単位で行う。"""

    document_type: str = ""
    case_category: str = ""
    language: str = ""
    amount_band: str = ""

    def to_dict(self) -> Dict[str, str]:
        """JSON 化可能な辞書へ変換する。"""
        return {
            "document_type": self.document_type,
            "case_category": self.case_category,
            "language": self.language,
            "amount_band": self.amount_band,
        }

    @classmethod
    def from_dict(cls, data: Optional[Dict[str, Any]]) -> "MaturityScope":
        """辞書から復元する。"""
        d = data or {}
        return cls(
            document_type=str(d.get("document_type", "")),
            case_category=str(d.get("case_category", "")),
            language=str(d.get("language", "")),
            amount_band=str(d.get("amount_band", "")),
        )

    def key(self) -> Tuple[str, str, str, str]:
        """ハッシュ・比較用のタプルキー。"""
        return (self.document_type, self.case_category, self.language, self.amount_band)


@dataclass(frozen=True)
class MaturityPolicy:
    """昇格・降格の政策パラメータ（既定値は仕様書 §3.5）。"""

    shadow_min_n: int = 100
    kappa_min: float = 0.80
    ood_recall_min: float = 0.90
    rolling_n: int = 200
    allow_l3: bool = True
    require_human_for_l3: bool = True

    @classmethod
    def from_dict(cls, data: Optional[Dict[str, Any]]) -> "MaturityPolicy":
        """辞書から政策を復元する（未知キーは無視）。"""
        d = data or {}
        return cls(
            shadow_min_n=int(d.get("shadow_min_n", 100)),
            kappa_min=float(d.get("kappa_min", 0.80)),
            ood_recall_min=float(d.get("ood_recall_min", 0.90)),
            rolling_n=int(d.get("rolling_n", 200)),
            allow_l3=bool(d.get("allow_l3", True)),
            require_human_for_l3=bool(d.get("require_human_for_l3", True)),
        )


@dataclass(frozen=True)
class MaturityEvidence:
    """昇格判定に使う観測証拠。"""

    shadow_n: int = 0
    rolling_n: int = 0
    kappa: float = 0.0
    ood_recall: float = 0.0
    unresolved_contradictions: int = 0
    calibration_n: int = 0
    alpha: float = 0.05
    rolling_far_upper: float = 1.0
    sprt_alarm: bool = False
    regression_passed: bool = True
    bundle_valid: bool = True
    sleep_recalibrated: bool = True
    human_approved: bool = False


@dataclass(frozen=True)
class MaturityState:
    """あるスコープの成熟度状態。"""

    level: MaturityLevel = MaturityLevel.L0_INITIAL
    scope: MaturityScope = field(default_factory=MaturityScope)
    shadow_n: int = 0
    rolling_n: int = 0
    kappa: float = 0.0
    ood_recall: float = 0.0
    last_demotion_reason: str = ""
    demotion_history: Tuple[str, ...] = ()
    promotion_count: int = 0

    def to_dict(self) -> Dict[str, Any]:
        """JSON 化可能な辞書へ変換する。"""
        return {
            "level": self.level.value,
            "scope": self.scope.to_dict(),
            "shadow_n": self.shadow_n,
            "rolling_n": self.rolling_n,
            "kappa": round(self.kappa, 6),
            "ood_recall": round(self.ood_recall, 6),
            "last_demotion_reason": self.last_demotion_reason,
            "demotion_history": list(self.demotion_history),
            "promotion_count": self.promotion_count,
        }


def promote(
    state: MaturityState,
    evidence: MaturityEvidence,
    policy: Optional[MaturityPolicy] = None,
) -> MaturityState:
    """成熟度を 1 段階昇格する（条件未達なら MaturityTransitionError）。"""
    pol = policy or MaturityPolicy()
    current = state.level

    if current == MaturityLevel.L0_INITIAL:
        if not evidence.bundle_valid:
            raise MaturityTransitionError("bundle_valid is required for L0 -> L1")
        if not evidence.regression_passed:
            raise MaturityTransitionError("Layer 1 regression tests must pass for L0 -> L1")
        return replace(
            state,
            level=MaturityLevel.L1_SHADOW,
            shadow_n=evidence.shadow_n,
            rolling_n=evidence.rolling_n,
            kappa=evidence.kappa,
            ood_recall=evidence.ood_recall,
            promotion_count=state.promotion_count + 1,
        )

    if current == MaturityLevel.L1_SHADOW:
        required_n = max(n_min(evidence.alpha), pol.shadow_min_n)
        if evidence.shadow_n < required_n:
            raise MaturityTransitionError(
                f"shadow_n={evidence.shadow_n} < required={required_n} for L1 -> L2"
            )
        if evidence.calibration_n < n_min(evidence.alpha):
            raise MaturityTransitionError(
                f"calibration_n={evidence.calibration_n} < n_min({evidence.alpha})={n_min(evidence.alpha)}"
            )
        if evidence.kappa < pol.kappa_min:
            raise MaturityTransitionError(f"kappa={evidence.kappa} < {pol.kappa_min}")
        if evidence.ood_recall < pol.ood_recall_min:
            raise MaturityTransitionError(f"ood_recall={evidence.ood_recall} < {pol.ood_recall_min}")
        if evidence.unresolved_contradictions > 0:
            raise MaturityTransitionError("unresolved contradictions remain")
        if evidence.sprt_alarm:
            raise MaturityTransitionError("SPRT alarm is active")
        if not evidence.regression_passed:
            raise MaturityTransitionError("regression tests must pass for L1 -> L2")
        return replace(
            state,
            level=MaturityLevel.L2_LIMITED_AUTO,
            shadow_n=evidence.shadow_n,
            rolling_n=evidence.rolling_n,
            kappa=evidence.kappa,
            ood_recall=evidence.ood_recall,
            promotion_count=state.promotion_count + 1,
        )

    if current == MaturityLevel.L2_LIMITED_AUTO:
        if not pol.allow_l3:
            raise MaturityTransitionError("L3 is disabled by policy")
        if evidence.rolling_n < pol.rolling_n:
            raise MaturityTransitionError(
                f"rolling_n={evidence.rolling_n} < required={pol.rolling_n} for L2 -> L3"
            )
        if evidence.rolling_far_upper > evidence.alpha:
            raise MaturityTransitionError(
                f"rolling FAR upper={evidence.rolling_far_upper} > alpha={evidence.alpha}"
            )
        if evidence.kappa < pol.kappa_min:
            raise MaturityTransitionError(f"kappa={evidence.kappa} < {pol.kappa_min}")
        if evidence.sprt_alarm:
            raise MaturityTransitionError("SPRT alarm is active")
        if not evidence.regression_passed:
            raise MaturityTransitionError("regression tests must pass for L2 -> L3")
        if not evidence.sleep_recalibrated:
            raise MaturityTransitionError("sleep recalibration is required for L2 -> L3")
        if pol.require_human_for_l3 and not evidence.human_approved:
            raise MaturityTransitionError("human approval is required for L2 -> L3")
        return replace(
            state,
            level=MaturityLevel.L3_BOUNDED_AUTONOMOUS,
            rolling_n=evidence.rolling_n,
            kappa=evidence.kappa,
            ood_recall=evidence.ood_recall,
            promotion_count=state.promotion_count + 1,
        )

    raise MaturityTransitionError("State is already at L3 (no higher level)")


_DEMOTION_TRIGGERS = {
    "beta_sprt_h1",
    "bernoulli_sprt_h1",
    "hard_trigger",
    "calibration_stale",
    "severe_initial_failure",
}


def demote(state: MaturityState, trigger: str, reason: str = "") -> MaturityState:
    """自動降格（Automatic Contraction）を適用する。

    - L2/L3 は即時 L1 Shadow へ降格（対象スコープのみ）。
    - L1 の ``severe_initial_failure`` は L0 へ差し戻す。
    - 未知のトリガは ValueError。
    """
    if trigger not in _DEMOTION_TRIGGERS:
        raise ValueError(f"Unknown demotion trigger: {trigger!r}")
    if state.level == MaturityLevel.L0_INITIAL:
        target = MaturityLevel.L0_INITIAL
    elif state.level == MaturityLevel.L1_SHADOW and trigger == "severe_initial_failure":
        target = MaturityLevel.L0_INITIAL
    else:
        target = MaturityLevel.L1_SHADOW
    event = f"{trigger}:{reason}" if reason else trigger
    return replace(
        state,
        level=target,
        last_demotion_reason=event,
        demotion_history=state.demotion_history + (event,),
    )


def threshold_allows_auto(threshold: Optional[ConformalThreshold], alpha: float) -> bool:
    """閾値が有効かつ n_cal >= n_min(alpha) を満たすかを返す（成熟度非依存）。"""
    if threshold is None or not threshold.admissible:
        return False
    if abs(threshold.alpha - float(alpha)) > 1e-12:
        return False
    return threshold.n_cal >= n_min(alpha)


def can_auto_decide(
    state: MaturityState,
    threshold: Optional[ConformalThreshold],
    score: float,
    alpha: float = 0.05,
) -> bool:
    """成熟度 L2/L3 かつ有効閾値かつ score <= lambda なら True。"""
    if state.level not in (MaturityLevel.L2_LIMITED_AUTO, MaturityLevel.L3_BOUNDED_AUTONOMOUS):
        return False
    if not threshold_allows_auto(threshold, alpha):
        return False
    assert threshold is not None
    return float(score) <= threshold.lam
