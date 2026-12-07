"""逐次確率比検定（SPRT）による探索打ち切り・異常検知モジュール。

統計的厳密性:
- 帰無仮説 H0: 無関係・負例（探索を早期打ち切りすべき状態）
- 対立仮説 H1: 有望・正例（探索を継続・採択すべき状態）
- 対数尤度比 Lambda_t = sum log(f_1(obs_k) / f_0(obs_k)):
  - Lambda_t >= A = log((1 - beta) / alpha) -> ACCEPT_H1（H1 採択＝有望確定）
  - Lambda_t <= B = log(beta / (1 - alpha)) -> ACCEPT_H0（H0 採択＝負例確定・早期打ち切り）
- 連続確率 p_t in (0, 1) には、尤度比恒等式 E_{H0}[exp(dLLR)] = 1 を厳密に満たす
  Beta 密度比モデル（mode="beta_density"）を用いる。
- 二値観測 x_t in {0, 1} には真のベルヌーイ SPRT（mode="bernoulli"）を用いる。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum
from typing import List, Literal

from .calibration import clip_prob

SPRTMode = Literal["beta_density", "bernoulli"]


class SPRTStatus(str, Enum):
    """SPRT の判定状態。"""

    CONTINUE = "continue"
    ACCEPT_H1 = "accept_h1"  # 対立仮説 H1 採択（有望・目標達成と確定）
    ACCEPT_H0 = "accept_h0"  # 帰無仮説 H0 採択（無関係・停滞と確定し早期打ち切り）


@dataclass(frozen=True)
class SPRTStep:
    """SPRT 1 ステップの記録。"""

    step: int
    observation: float
    delta_llr: float
    cumulative_llr: float
    status: SPRTStatus


def _log_beta(a: float, b: float) -> float:
    """対数ベータ関数 log B(a, b) = lgamma(a) + lgamma(b) - lgamma(a + b)。"""
    return math.lgamma(a) + math.lgamma(b) - math.lgamma(a + b)


def _digamma(x: float) -> float:
    """ディガンマ関数 psi(x) = d/dx ln Gamma(x) の高精度漸近近似（stdlib のみ）。"""
    if x <= 0.0:
        raise ValueError("digamma requires x > 0")
    result = 0.0
    while x < 8.0:
        result -= 1.0 / x
        x += 1.0
    inv = 1.0 / x
    inv2 = inv * inv
    # Stirling 展開（x >= 8 で 1e-12 以上の精度）
    result += math.log(x) - 0.5 * inv - inv2 * (
        1.0 / 12.0 - inv2 * (1.0 / 120.0 - inv2 * (1.0 / 252.0 - inv2 / 240.0))
    )
    return result


class SPRTMonitor:
    """厳密な対数尤度比に基づく SPRT 早期打ち切り制御器。

    Attributes:
        mode: "beta_density"（連続確率 p_t 用）または "bernoulli"（二値観測 x_t 用）。
    """

    def __init__(
        self,
        theta0: float = 0.20,
        theta1: float = 0.70,
        alpha: float = 0.05,
        beta: float = 0.10,
        mode: SPRTMode = "beta_density",
        concentration: float = 4.0,
        binarize_threshold: float = 0.5,
        prob_epsilon: float = 1e-4,
    ) -> None:
        """SPRTMonitor を初期化する。

        Args:
            theta0: H0（負例）での期待関連確率（Beta モードでは平均、Bernoulli モードでは成功確率）。
            theta1: H1（正例）での期待関連確率（theta0 < theta1）。
            alpha: 第一種過誤率上限 P(ACCEPT_H1 | H0)。
            beta: 第二種過誤率上限 P(ACCEPT_H0 | H1)（正解の誤打ち切り率上限）。
            mode: "beta_density"（連続確率の真の密度比）または "bernoulli"（二値化観測）。
            concentration: Beta 分布の集中度パラメータ kappa = a + b (> 0)。
                a_i = theta_i * kappa, b_i = (1 - theta_i) * kappa と設定する。
            binarize_threshold: mode="bernoulli" で確率を二値化する場合の閾値。
            prob_epsilon: 連続確率のクリップ下限（Beta 密度発散防止）。
        """
        if not (0.0 < theta0 < theta1 < 1.0):
            raise ValueError("Must satisfy 0 < theta0 < theta1 < 1")
        if not (0.0 < alpha < 0.5 and 0.0 < beta < 0.5):
            raise ValueError("alpha and beta must be in (0, 0.5)")
        if mode not in ("beta_density", "bernoulli"):
            raise ValueError(f"Unsupported SPRT mode: {mode}")
        if concentration <= 0.0:
            raise ValueError("concentration must be positive")

        self._theta0 = theta0
        self._theta1 = theta1
        self._alpha = alpha
        self._beta = beta
        self._mode: SPRTMode = mode
        self._kappa = concentration
        self._bin_thresh = binarize_threshold
        self._epsilon = prob_epsilon

        # Beta(a0, b0) vs Beta(a1, b1) パラメータ
        self._a0 = theta0 * concentration
        self._b0 = (1.0 - theta0) * concentration
        self._a1 = theta1 * concentration
        self._b1 = (1.0 - theta1) * concentration
        self._log_norm_ratio = _log_beta(self._a0, self._b0) - _log_beta(self._a1, self._b1)

        # Wald の境界（H1 採択上界 A > 0, H0 採択下界 B < 0）
        self._upper_bound = math.log((1.0 - beta) / alpha)
        self._lower_bound = math.log(beta / (1.0 - alpha))

        self._llr = 0.0
        self.history: List[SPRTStep] = []

    @property
    def mode(self) -> SPRTMode:
        """使用中の尤度比モデル。"""
        return self._mode

    @property
    def upper_bound(self) -> float:
        """H1 採択閾値 A = log((1 - beta) / alpha)。"""
        return self._upper_bound

    @property
    def lower_bound(self) -> float:
        """H0 採択（打ち切り）閾値 B = log(beta / (1 - alpha))。"""
        return self._lower_bound

    @property
    def cumulative_llr(self) -> float:
        """現在の累積対数尤度比。"""
        return self._llr

    def reset(self) -> None:
        """累積対数尤度比と履歴を初期化する。"""
        self._llr = 0.0
        self.history.clear()

    def delta_llr(self, observation: float) -> float:
        """単一観測に対する真の対数尤度比増分 log(f_1(x) / f_0(x)) を計算する。"""
        if self._mode == "beta_density":
            p = clip_prob(observation, self._epsilon)
            return (
                self._log_norm_ratio
                + (self._a1 - self._a0) * math.log(p)
                + (self._b1 - self._b0) * math.log(1.0 - p)
            )

        # mode == "bernoulli": 厳密な二値観測 x in {0, 1}
        x = 1 if observation >= self._bin_thresh else 0
        if x == 1:
            return math.log(self._theta1 / self._theta0)
        return math.log((1.0 - self._theta1) / (1.0 - self._theta0))

    def expected_delta_llr(self, hypothesis: Literal["H0", "H1"]) -> float:
        """H0 または H1 のもとでの 1ステップあたり期待対数尤度比 E[dLLR | H] を解析計算する。

        H0 下では -D_KL(f_0 || f_1) < 0、H1 下では +D_KL(f_1 || f_0) > 0 となる。
        """
        if self._mode == "bernoulli":
            p = self._theta0 if hypothesis == "H0" else self._theta1
            return p * math.log(self._theta1 / self._theta0) + (1.0 - p) * math.log(
                (1.0 - self._theta1) / (1.0 - self._theta0)
            )

        # Beta 分布での E[log p] = psi(a) - psi(a + b), E[log(1-p)] = psi(b) - psi(a + b)
        a, b = (self._a0, self._b0) if hypothesis == "H0" else (self._a1, self._b1)
        psi_ab = _digamma(a + b)
        e_log_p = _digamma(a) - psi_ab
        e_log_1mp = _digamma(b) - psi_ab
        return self._log_norm_ratio + (self._a1 - self._a0) * e_log_p + (self._b1 - self._b0) * e_log_1mp

    def wald_expected_steps(self, hypothesis: Literal["H0", "H1"]) -> float:
        """i.i.d. かつ overshoot 無視近似のもとでの Wald 期待停止ステップ数 E[N | H] を返す。"""
        mu = self.expected_delta_llr(hypothesis)
        if hypothesis == "H0":
            num = (1.0 - self._alpha) * self._lower_bound + self._alpha * self._upper_bound
        else:
            num = self._beta * self._lower_bound + (1.0 - self._beta) * self._upper_bound
        return num / mu

    def update(self, prob: float) -> SPRTStatus:
        """観測を受け取り、対数尤度比を更新して判定を返す。

        Args:
            prob: 観測確率値 p in [0, 1]（bernoulli モードでは binarize_threshold で二値化）。

        Returns:
            SPRTStatus (CONTINUE / ACCEPT_H1 / ACCEPT_H0)。
        """
        obs = clip_prob(prob, self._epsilon) if self._mode == "beta_density" else (
            1.0 if prob >= self._bin_thresh else 0.0
        )
        delta = self.delta_llr(obs)
        self._llr += delta

        if self._llr >= self._upper_bound:
            status = SPRTStatus.ACCEPT_H1
        elif self._llr <= self._lower_bound:
            status = SPRTStatus.ACCEPT_H0
        else:
            status = SPRTStatus.CONTINUE

        self.history.append(
            SPRTStep(
                step=len(self.history) + 1,
                observation=obs,
                delta_llr=delta,
                cumulative_llr=self._llr,
                status=status,
            )
        )
        return status
