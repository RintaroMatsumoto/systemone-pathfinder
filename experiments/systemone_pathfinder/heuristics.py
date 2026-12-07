"""Heuristic Best-First Search 用の軽量ヒューリスティック関数 h(n) モジュール。

注意:
    トークン一致度に基づくヒューリスティックは許容性（0 <= h(n) <= h*(n)）を
    一般には満たさないため、数学的には厳密な A* ではなく
    Heuristic Best-First Search（非許容ヒューリスティック付き探索）として位置づける。
    ただし最低限の整合条件として、ゴール候補となる葉ノードでは h(leaf) = 0.0 を保証する。
"""

from __future__ import annotations

import math

from .baselines import tokenize_text
from .calibration import clip_prob
from .tree_search import TreeNode


def keyword_overlap_heuristic(
    query: str,
    node: TreeNode,
    weight: float = 0.5,
    epsilon: float = 1e-6,
) -> float:
    """クエリとノード名・要約のトークン一致度から残余コスト推定値 h(n) を算出する。

    Args:
        query: 探索クエリ。
        node: 評価対象ノード。葉ノード（is_leaf=True）では必ず 0.0 を返す。
        weight: ヒューリスティック重み lambda (>= 0)。
        epsilon: ゼロ回避下限。

    Returns:
        推定残余コスト h(n) >= 0。葉ノードでは厳密に 0.0。
    """
    if node.is_leaf or weight <= 0.0:
        return 0.0
    q_tokens = set(tokenize_text(query))
    if not q_tokens:
        return 0.0
    n_tokens = set(tokenize_text(f"{node.label} {node.summary}"))
    overlap = len(q_tokens & n_tokens) / len(q_tokens)
    # 完全一致で h=0、不一致でも極端にならないよう 0.15 を下限とする
    score = clip_prob(0.15 + 0.85 * overlap, epsilon)
    return weight * (-math.log(score))
