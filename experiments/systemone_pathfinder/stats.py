"""ベンチマーク評価用のノンパラメトリック統計検定・信頼区間モジュール（stdlib のみ）。

- 二値ペア比較（Recall@1 / Recall@3）: McNemar 正確検定
- 連続値ペア比較（遅延・展開数・MRR 等）: Wilcoxon 符号順位検定
- 二項比率信頼区間: Clopper-Pearson 正確 95% CI
- 任意指標の信頼区間: Bootstrap パーセンタイル 95% CI
"""

from __future__ import annotations

import math
import random
from typing import Dict, List, Sequence, Tuple


def mcnemar_exact_test(
    method_a: Sequence[bool],
    method_b: Sequence[bool],
) -> Dict[str, float]:
    """二値ペアデータに対する McNemar 正確検定（両側）を実行する。

    Args:
        method_a: 手法 A の各クエリ成否列（bool）。
        method_b: 手法 B の各クエリ成否列（bool）。

    Returns:
        b（A のみ正解）, c（B のみ正解）, n_discordant, p_value を含む辞書。
    """
    if len(method_a) != len(method_b):
        raise ValueError("method_a and method_b must have the same length")
    b = sum(1 for a, bb in zip(method_a, method_b) if bool(a) and not bool(bb))
    c = sum(1 for a, bb in zip(method_a, method_b) if not bool(a) and bool(bb))
    n_disc = b + c
    if n_disc == 0:
        return {"a_only": 0.0, "b_only": 0.0, "n_discordant": 0.0, "p_value": 1.0}

    k = min(b, c)
    tail = sum(math.comb(n_disc, i) * (0.5 ** n_disc) for i in range(0, k + 1))
    p_value = min(1.0, 2.0 * tail)
    return {
        "a_only": float(b),
        "b_only": float(c),
        "n_discordant": float(n_disc),
        "p_value": p_value,
    }


def wilcoxon_signed_rank_test(
    x: Sequence[float],
    y: Sequence[float],
) -> Dict[str, float]:
    """連続／順序ペアデータに対する Wilcoxon 符号順位検定（両側・正規近似＋連続修正）を実行する。

    Args:
        x: 手法 A の計測値列。
        y: 手法 B の計測値列。

    Returns:
        n_nonzero, w_plus, w_minus, w_stat, z_score, p_value を含む辞書。
    """
    if len(x) != len(y):
        raise ValueError("x and y must have the same length")
    diffs = [float(a) - float(b) for a, b in zip(x, y) if not math.isclose(float(a), float(b), abs_tol=1e-12)]
    n = len(diffs)
    if n == 0:
        return {"n_nonzero": 0.0, "w_plus": 0.0, "w_minus": 0.0, "w_stat": 0.0, "z_score": 0.0, "p_value": 1.0}

    # 絶対値昇順で平均順位（タイ補正込み）を付与
    indexed = sorted(((abs(d), 1 if d > 0 else -1) for d in diffs), key=lambda t: t[0])
    w_plus = 0.0
    w_minus = 0.0
    tie_correction = 0.0
    i = 0
    while i < n:
        j = i
        while j + 1 < n and math.isclose(indexed[j + 1][0], indexed[i][0], abs_tol=1e-12):
            j += 1
        avg_rank = 0.5 * ((i + 1) + (j + 1))
        tie_size = j - i + 1
        if tie_size > 1:
            tie_correction += tie_size * (tie_size * tie_size - 1)
        for k in range(i, j + 1):
            if indexed[k][1] > 0:
                w_plus += avg_rank
            else:
                w_minus += avg_rank
        i = j + 1

    w_stat = min(w_plus, w_minus)
    mean_w = n * (n + 1) / 4.0
    var_w = (n * (n + 1) * (2 * n + 1) - 0.5 * tie_correction) / 24.0
    if var_w <= 0.0:
        return {
            "n_nonzero": float(n),
            "w_plus": w_plus,
            "w_minus": w_minus,
            "w_stat": w_stat,
            "z_score": 0.0,
            "p_value": 1.0,
        }
    z = (abs(w_stat - mean_w) - 0.5) / math.sqrt(var_w)
    z = max(0.0, z)
    p_value = math.erfc(z / math.sqrt(2.0))
    return {
        "n_nonzero": float(n),
        "w_plus": w_plus,
        "w_minus": w_minus,
        "w_stat": w_stat,
        "z_score": z,
        "p_value": min(1.0, max(0.0, p_value)),
    }


def clopper_pearson_ci(
    successes: int,
    trials: int,
    alpha: float = 0.05,
) -> Tuple[float, float]:
    """二項比率に対する Clopper-Pearson 正確 (1 - alpha) 信頼区間を返す。"""
    if trials <= 0 or not (0 <= successes <= trials):
        raise ValueError("Invalid successes/trials")
    if not (0.0 < alpha < 1.0):
        raise ValueError("alpha must be in (0, 1)")

    def _upper_tail(k: int, n: int, p: float) -> float:
        return sum(math.comb(n, i) * (p ** i) * ((1.0 - p) ** (n - i)) for i in range(k, n + 1))

    def _lower_tail(k: int, n: int, p: float) -> float:
        return sum(math.comb(n, i) * (p ** i) * ((1.0 - p) ** (n - i)) for i in range(0, k + 1))

    lo, hi = 0.0, 1.0
    if successes > 0:
        a, b = 0.0, 1.0
        for _ in range(60):
            m = 0.5 * (a + b)
            if _upper_tail(successes, trials, m) < alpha / 2.0:
                a = m
            else:
                b = m
        lo = 0.5 * (a + b)

    if successes < trials:
        a, b = 0.0, 1.0
        for _ in range(60):
            m = 0.5 * (a + b)
            if _lower_tail(successes, trials, m) < alpha / 2.0:
                b = m
            else:
                a = m
        hi = 0.5 * (a + b)

    return lo, hi


def bootstrap_ci(
    values: Sequence[float],
    n_resamples: int = 2000,
    alpha: float = 0.05,
    seed: int = 42,
) -> Tuple[float, float]:
    """標本平均に対する非復元ではない Bootstrap パーセンタイル (1 - alpha) 信頼区間を返す。"""
    if not values:
        raise ValueError("values must not be empty")
    rng = random.Random(seed)
    n = len(values)
    means: List[float] = []
    for _ in range(n_resamples):
        sample = [values[rng.randrange(n)] for _ in range(n)]
        means.append(sum(sample) / n)
    means.sort()
    lo_idx = max(0, int(math.floor((alpha / 2.0) * n_resamples)))
    hi_idx = min(n_resamples - 1, int(math.ceil((1.0 - alpha / 2.0) * n_resamples)) - 1)
    return means[lo_idx], means[hi_idx]
