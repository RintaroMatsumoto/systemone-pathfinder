"""確率クリッピング・温度スケーリング・対数コスト変換・較正指標（ECE/Brier）モジュール。"""

from __future__ import annotations

import math
from typing import Dict, Sequence, Tuple


def clip_prob(prob: float, epsilon: float = 1e-6) -> float:
    """ゼロ除算や無限大を防ぐため確率を [epsilon, 1 - epsilon] にクリップする。

    Args:
        prob: 元の確率値。
        epsilon: 下限・上限マージン。

    Returns:
        クリップ済みの確率値。
    """
    if epsilon <= 0.0 or epsilon >= 0.5:
        raise ValueError("epsilon must be in (0, 0.5)")
    return min(max(float(prob), epsilon), 1.0 - epsilon)


def apply_temperature_scaling(
    probs: Dict[str, float],
    temperature: float = 1.0,
    epsilon: float = 1e-6,
) -> Dict[str, float]:
    """離散確率分布（和=1）に温度スケーリング p_i^(1/T) / Z_T を適用して再正規化する。

    注意:
        対数コストへ変換すると -log(p_i^(T)) = (1/T)(-log p_i) + log(Z_T) となり、
        分配関数 Z_T = sum_j p_j^(1/T) が親ノードごとに加算される。

    Args:
        probs: ラベルをキー、非負スコアまたは確率を値とする辞書。
        temperature: 温度パラメータ (> 0)。1.0 より大きいと分布が平滑化される。
        epsilon: ゼロ回避用のクリップ下限。

    Returns:
        温度スケーリング後の正規化確率辞書（和=1）。
    """
    if not probs:
        return {}
    if temperature <= 0.0:
        raise ValueError("temperature must be positive")
    if math.isclose(temperature, 1.0, rel_tol=1e-9):
        clipped = {k: clip_prob(v, epsilon) for k, v in probs.items()}
        total = sum(clipped.values())
        return {k: v / total for k, v in clipped.items()}

    inv_t = 1.0 / temperature
    scaled = {k: math.pow(clip_prob(v, epsilon), inv_t) for k, v in probs.items()}
    total = sum(scaled.values())
    return {k: v / total for k, v in scaled.items()}


def apply_binary_temperature_scaling(
    prob: float,
    temperature: float = 1.0,
    epsilon: float = 1e-6,
) -> float:
    """独立ベルヌーイ確率（noul）に対しロジット温度スケーリング sigmoid(logit(p) / T) を適用する。

    Args:
        prob: 元のベルヌーイ確率値 p in (0, 1)。
        temperature: 温度パラメータ (> 0)。
        epsilon: ゼロ・イチ回避用のクリップ下限。

    Returns:
        温度スケーリング後のベルヌーイ確率値。
    """
    if temperature <= 0.0:
        raise ValueError("temperature must be positive")
    safe_p = clip_prob(prob, epsilon)
    if math.isclose(temperature, 1.0, rel_tol=1e-9):
        return safe_p
    logit = math.log(safe_p / (1.0 - safe_p))
    scaled_logit = logit / temperature
    if scaled_logit >= 0.0:
        z = math.exp(-scaled_logit)
        out = 1.0 / (1.0 + z)
    else:
        z = math.exp(scaled_logit)
        out = z / (1.0 + z)
    return clip_prob(out, epsilon)


def prob_to_cost(prob: float, epsilon: float = 1e-6) -> float:
    """確率 p を非負の対数コスト -log(p) に変換する。

    Args:
        prob: 確率値 (0..1)。
        epsilon: クリップ下限。

    Returns:
        対数コスト (-ln(p_safe) >= 0)。
    """
    safe_p = clip_prob(prob, epsilon)
    return -math.log(safe_p)


def compute_brier_score(probs: Sequence[float], labels: Sequence[int]) -> float:
    """Brier Score（確率予測と二値ラベルの平均二乗誤差）を計算する。

    Args:
        probs: 予測確率列 p_i in [0, 1]。
        labels: 正解ラベル列 y_i in {0, 1}。

    Returns:
        Brier Score (>= 0、小さいほど良好)。
    """
    if len(probs) != len(labels):
        raise ValueError("probs and labels must have the same length")
    if not probs:
        raise ValueError("probs must not be empty")
    return sum((float(p) - int(y)) ** 2 for p, y in zip(probs, labels)) / len(probs)


def compute_ece(
    probs: Sequence[float],
    labels: Sequence[int],
    num_bins: int = 10,
) -> Tuple[float, list[Dict[str, float]]]:
    """Expected Calibration Error (ECE) とビン別信頼度統計を計算する。

    Args:
        probs: 予測確率列 p_i in [0, 1]。
        labels: 正解ラベル列 y_i in {0, 1}。
        num_bins: 等幅ビン数 (>= 1)。

    Returns:
        (ece, bin_stats) のタプル。
    """
    if len(probs) != len(labels):
        raise ValueError("probs and labels must have the same length")
    if not probs:
        raise ValueError("probs must not be empty")
    if num_bins < 1:
        raise ValueError("num_bins must be >= 1")

    n = len(probs)
    bins: list[list[Tuple[float, int]]] = [[] for _ in range(num_bins)]
    for p_raw, y_raw in zip(probs, labels):
        p = min(max(float(p_raw), 0.0), 1.0)
        y = 1 if int(y_raw) else 0
        idx = min(int(p * num_bins), num_bins - 1)
        bins[idx].append((p, y))

    ece = 0.0
    stats: list[Dict[str, float]] = []
    for b_idx, items in enumerate(bins):
        lo = b_idx / num_bins
        hi = (b_idx + 1) / num_bins
        if not items:
            stats.append({"bin_low": lo, "bin_high": hi, "count": 0.0, "avg_conf": 0.0, "avg_acc": 0.0})
            continue
        avg_conf = sum(p for p, _ in items) / len(items)
        avg_acc = sum(y for _, y in items) / len(items)
        weight = len(items) / n
        ece += weight * abs(avg_acc - avg_conf)
        stats.append(
            {
                "bin_low": lo,
                "bin_high": hi,
                "count": float(len(items)),
                "avg_conf": avg_conf,
                "avg_acc": avg_acc,
            }
        )
    return ece, stats
