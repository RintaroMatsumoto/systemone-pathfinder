# -*- coding: utf-8 -*-
"""L-01: 順序バイアス検証（CurlRatio × symmetric_eval）。

仮説: 判定モデルへのペア質問の確率は提示順に依存し、その歪みは HodgeRank の
CurlRatio（矛盾成分）に現れる。したがって「CurlRatio が高いクラスタほど、
両方向評価（symmetric_eval）の改善幅が大きい」はずである。

設計:
- クラスタ（同じ話題の改訂版 v1..vM）を合成し、全ペアを (A,B) と (B,A) の両方向で質問する。
- 対称性誤差 e = |p(A→B) + p(B→A) - 1| と、対数オッズの非対称性
  delta = logit(p(A→B)) + logit(p(B→A)) を測る（p(B→A) = 1 - p(A→B) なら delta = 0）。
- 同じクラスタで DecisionSorter を symmetric_eval なし/ありで実行し、
  CurlRatio・Kendall τ を比較する。
- クラスタ単位で「CurlRatio ↔ 平均対称性誤差」「CurlRatio ↔ τ 改善幅」の相関を見る。

使い方:
    py experiments/exp_l01_order_symmetry.py --dry-run          # モックで設計確認（書き込みなし）
    py experiments/exp_l01_order_symmetry.py --provider systemone  # 実機（要 DECIDER_ENDPOINT）
"""

from __future__ import annotations

import argparse
import json
import math
import random
import sys
from pathlib import Path
from typing import Any, Dict, List, Sequence, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from systemone_pathfinder.client import DecisionClient, MockDecisionClient  # noqa: E402
from systemone_pathfinder.decision_sort import DecisionSorter, SortItem, kendall_tau  # noqa: E402

RESULTS_PATH = Path(__file__).resolve().parent / "l01_order_symmetry_results.json"
CRITERION = "Sort from OLDER/INITIAL version to NEWEST/REVISED version."


def _clip(p: float, eps: float = 1e-6) -> float:
    """確率を開区間 (eps, 1-eps) に収める。"""
    return min(1.0 - eps, max(eps, p))


def _logit(p: float) -> float:
    """クリップ済み確率の対数オッズ。"""
    q = _clip(p)
    return math.log(q / (1.0 - q))


def _extract_noul(answer: Dict[str, Any]) -> float:
    """noul 応答から確率を取り出す。"""
    for key in ("noul", "probability", "confidence"):
        if key in answer and answer[key] is not None:
            return float(answer[key])
    return 0.5


def make_clusters(n_clusters: int, items_per_cluster: int, seed: int = 42) -> List[List[SortItem]]:
    """同じ話題の改訂版 v1..vM からなるクラスタを作る（v1 が最古、vM が最新）。"""
    rng = random.Random(seed)
    topics = [
        ("経費精算規程", "交通費と宿泊費の上限、領収書の保存期間、承認フローについて定める。"),
        ("情報セキュリティ規程", "パスワード管理、多要素認証、端末の紛失時の対応について定める。"),
        ("採用面接手順", "面接官の割り当て、評価シート、候補者へのフィードバックについて定める。"),
        ("請求書処理フロー", "請求書の受領、三点照合、支払承認、保管方法について定める。"),
        ("障害対応手順", "検知、一次切り分け、エスカレーション、事後レビューについて定める。"),
        ("研修カリキュラム", "年間の研修計画、受講記録、資格取得の支援について定める。"),
    ]
    clusters: List[List[SortItem]] = []
    for c in range(n_clusters):
        topic, base = topics[c % len(topics)]
        items: List[SortItem] = []
        for v in range(1, items_per_cluster + 1):
            extra = rng.choice(["", "運用負荷を考慮し表現を明確化した。", "関連部署の合意を反映した。"])
            text = (
                f"{topic} 第{v}版。{base} 改訂{v}: 上限額は{1000 * v}円、承認は{max(1, v - 1)}段階とする。{extra}"
            )
            items.append(SortItem(item_id=f"{topic}_v{v}", title=f"{topic}_v{v}.txt", preview_text=text, full_text=text))
        clusters.append(items)
    return clusters


def probe_pair(client: DecisionClient, a: SortItem, b: SortItem, criterion: str = CRITERION) -> float:
    """1 ペアを「A が B より先か」で質問し、Yes の確率を返す。"""
    state = (
        f"Criterion: {criterion}\n"
        f"Target Item ({a.title}): {a.full_text[:400]}\n"
        f"Compare with ({b.title}): {b.full_text[:400]}"
    )
    questions = {
        "cmp": {
            "type": "noul",
            "instructions": f"Under the Criterion, in Pair 0, should A '{a.title}' come BEFORE B '{b.title}'?",
        }
    }
    resp = client.decide(state=state, questions=questions)
    return _clip(_extract_noul(resp.answers.get("cmp", {})))


def measure_cluster(client: DecisionClient, items: Sequence[SortItem]) -> Dict[str, Any]:
    """1 クラスタで双方向プローブと symmetric_eval の比較を行う。"""
    n = len(items)
    pair_rows: List[Dict[str, Any]] = []
    for i in range(n):
        for j in range(i + 1, n):
            a, b = items[i], items[j]
            p_ab = probe_pair(client, a, b)
            p_ba = probe_pair(client, b, a)
            pair_rows.append(
                {
                    "a": a.item_id,
                    "b": b.item_id,
                    "p_ab": round(p_ab, 4),
                    "p_ba": round(p_ba, 4),
                    "symmetry_error": round(abs(p_ab + p_ba - 1.0), 4),
                    "log_odds_asymmetry": round(_logit(p_ab) + _logit(p_ba), 4),
                }
            )

    truth = [it.item_id for it in items]  # v1..vM が真の順序
    raw = DecisionSorter(client=client, max_api_calls=400, seed=42, symmetric_eval=False).sort(
        items, criterion=CRITERION
    )
    sym = DecisionSorter(client=client, max_api_calls=400, seed=42, symmetric_eval=True).sort(
        items, criterion=CRITERION
    )
    tau_raw = kendall_tau(truth, raw.ordered_ids)
    tau_sym = kendall_tau(truth, sym.ordered_ids)
    mean_error = sum(r["symmetry_error"] for r in pair_rows) / max(1, len(pair_rows))
    return {
        "n_items": n,
        "n_pairs": len(pair_rows),
        "mean_symmetry_error": round(mean_error, 4),
        "mean_abs_log_odds_asymmetry": round(
            sum(abs(r["log_odds_asymmetry"]) for r in pair_rows) / max(1, len(pair_rows)), 4
        ),
        "curl_ratio_raw": round(raw.curl_ratio, 4),
        "curl_ratio_symmetric": round(sym.curl_ratio, 4),
        "tau_raw": round(tau_raw, 4),
        "tau_symmetric": round(tau_sym, 4),
        "tau_improvement": round(tau_sym - tau_raw, 4),
        "api_calls_raw": raw.api_calls,
        "api_calls_symmetric": sym.api_calls,
        "pairs": pair_rows,
    }


def _pearson(xs: Sequence[float], ys: Sequence[float]) -> float | None:
    """ピアソン相関係数（分散 0 なら None）。"""
    n = len(xs)
    if n < 2:
        return None
    mx, my = sum(xs) / n, sum(ys) / n
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    den = math.sqrt(sum((x - mx) ** 2 for x in xs) * sum((y - my) ** 2 for y in ys))
    return round(num / den, 4) if den > 1e-12 else None


def _spearman(xs: Sequence[float], ys: Sequence[float]) -> float | None:
    """スピアマン順位相関係数（順位に直してピアソン）。"""

    def ranks(vals: Sequence[float]) -> List[float]:
        order = sorted(range(len(vals)), key=lambda i: vals[i])
        r = [0.0] * len(vals)
        for rank, idx in enumerate(order, start=1):
            r[idx] = float(rank)
        return r

    return _pearson(ranks(xs), ranks(ys))


def run_experiment(
    client: DecisionClient,
    n_clusters: int = 6,
    items_per_cluster: int = 6,
    seed: int = 42,
) -> Dict[str, Any]:
    """クラスタ群で L-01 を実行し、結果辞書を返す。"""
    clusters = make_clusters(n_clusters, items_per_cluster, seed=seed)
    rows = [measure_cluster(client, items) for items in clusters]
    curls = [r["curl_ratio_raw"] for r in rows]
    errors = [r["mean_symmetry_error"] for r in rows]
    improvements = [r["tau_improvement"] for r in rows]
    return {
        "experiment": "L-01 order symmetry vs CurlRatio",
        "criterion": CRITERION,
        "n_clusters": n_clusters,
        "items_per_cluster": items_per_cluster,
        "seed": seed,
        "clusters": rows,
        "correlations": {
            "curl_vs_symmetry_error_pearson": _pearson(curls, errors),
            "curl_vs_symmetry_error_spearman": _spearman(curls, errors),
            "curl_vs_tau_improvement_pearson": _pearson(curls, improvements),
            "curl_vs_tau_improvement_spearman": _spearman(curls, improvements),
        },
        "summary": {
            "mean_symmetry_error": round(sum(errors) / max(1, len(errors)), 4),
            "mean_curl_ratio_raw": round(sum(curls) / max(1, len(curls)), 4),
            "mean_tau_raw": round(sum(r["tau_raw"] for r in rows) / max(1, len(rows)), 4),
            "mean_tau_symmetric": round(sum(r["tau_symmetric"] for r in rows) / max(1, len(rows)), 4),
        },
    }


def make_biased_mock_scorer(position_bias: float = 0.25, base_conf: float = 0.9) -> Any:
    """順序バイアス付きの判定を返すモック・スコアラー（v 番号で真偽を決め、先頭を贔屓する）。"""

    def version_of(name: str) -> int:
        marker = name.rsplit("_v", 1)
        return int(marker[1].split(".")[0]) if len(marker) == 2 and marker[1][:1].isdigit() else 0

    def scorer(state: str, q_spec: Dict[str, Any]) -> Dict[str, Any]:
        import re

        instructions = str(q_spec.get("instructions", ""))
        names = re.findall(r"'([^']+)'", instructions)
        if len(names) < 2:
            return {"probability": 0.5}
        first, second = names[0], names[1]
        v_first, v_second = version_of(first), version_of(second)
        if v_first == v_second:
            return {"probability": 0.5}
        p_true = base_conf if v_first < v_second else 1.0 - base_conf
        # 先に提示された側を選びやすい、という位置バイアス
        return {"probability": min(0.99, max(0.01, p_true + position_bias))}

    return scorer


def main(argv: Sequence[str] | None = None) -> int:
    """CLI エントリーポイント。"""
    parser = argparse.ArgumentParser(description="L-01: 順序バイアス検証（CurlRatio × symmetric_eval）")
    parser.add_argument("--provider", choices=["mock", "systemone", "gemini"], default="mock")
    parser.add_argument("--clusters", type=int, default=6)
    parser.add_argument("--items-per-cluster", type=int, default=6)
    parser.add_argument("--position-bias", type=float, default=0.25, help="モック専用の位置バイアス")
    parser.add_argument("--dry-run", action="store_true", help="実行するが結果を書き込まない")
    parser.add_argument("--out", type=Path, default=RESULTS_PATH)
    args = parser.parse_args(argv)

    if args.provider == "mock":
        client: DecisionClient = MockDecisionClient(scorer=make_biased_mock_scorer(args.position_bias))
    else:
        from systemone_pathfinder.config import load_config
        from systemone_pathfinder.providers import create_client

        client = create_client(load_config(Path.cwd()))

    result = run_experiment(client, args.clusters, args.items_per_cluster)
    result["provider"] = args.provider

    if args.dry_run:
        print(json.dumps({"provider": args.provider, "correlations": result["correlations"],
                          "summary": result["summary"]}, ensure_ascii=False, indent=2))
        return 0

    args.out.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"saved {args.out}")
    print(json.dumps(result["correlations"], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
