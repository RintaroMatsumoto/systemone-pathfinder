# -*- coding: utf-8 -*-
"""Stage 3 時間メタデータ連携の反証テスト：到着順逆転（Retroactive Import）ベンチマーク。

古い版が後からインポートされた（到着順と本文上の真の版順が逆転している）ケースで、
4 モード（content_only / prompt / prompt_prior / metadata_only）が
「内容の明示的な版番号を優先して到着順を覆せるか」を検証する。

使い方:
    py experiments/exp_stage3_temporal_reversal.py --provider systemone --out experiments/stage3_temporal_reversal_e2b.json
    py experiments/exp_stage3_temporal_reversal.py --provider rule --out experiments/stage3_temporal_reversal_rule.json
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from memory_store_contract import MemoryEntry  # noqa: E402
from sleep_memory_core import curate_memory  # noqa: E402
from sleep_memory_datasets import build_memory_corpus  # noqa: E402
from systemone_pathfinder.client import DecisionClient, MockDecisionClient  # noqa: E402


def build_reversed_arrival_entries(
    seed: int = 42,
    n_topics: int = 8,
    versions_per_topic: int = 3,
) -> Tuple[List[MemoryEntry], Dict[str, str]]:
    """本文に明示的な版番号（第1版〜第3版）がある改訂群を、逆順到着（v3→v2→v1）で並べる。

    ID は到着順（imp_001, imp_002, ...）に振り直し、ID からの版番号リークを防ぐ。
    valid_from は未設定（移行でタイムスタンプが欠落・信頼不能な状況を再現）。

    Returns:
        (entries, truth_latest_by_topic)
    """
    corpus = build_memory_corpus(
        seed=seed,
        n_topics=n_topics,
        versions_per_topic=versions_per_topic,
        hard_mode=False,
    )
    by_topic: Dict[str, List[Tuple[int, MemoryEntry]]] = {}
    for entry in corpus.all_entries():
        lb = corpus.labels.get(entry.id, {})
        if lb.get("kind") == "revision":
            by_topic.setdefault(str(lb["topic"]), []).append((int(lb["version"]), entry))

    entries: List[MemoryEntry] = []
    truth_latest: Dict[str, str] = {}
    seq = 0
    for topic, revs in by_topic.items():
        # 真の最新版（v3）を先に到着させ、旧版（v2, v1）を後から到着させる
        revs.sort(key=lambda x: x[0], reverse=True)
        for version, orig in revs:
            seq += 1
            new_id = f"imp_{seq:03d}"
            entries.append(
                MemoryEntry(
                    id=new_id,
                    text=orig.text,
                    topic=topic,
                    valid_from=None,
                    source=f"retroactive-import-{seq}",
                    sensitivity="internal",
                )
            )
            if version == versions_per_topic:
                truth_latest[topic] = new_id
    return entries, truth_latest


def build_client(provider: str) -> DecisionClient:
    """プロバイダ名から DecisionClient を構築する。"""
    if provider == "mock":
        return MockDecisionClient()
    if provider == "rule":
        from memory_baselines import RuleDecisionClient

        return RuleDecisionClient()
    from systemone_pathfinder.config import load_config
    from systemone_pathfinder.providers import create_client

    return create_client(load_config(Path.cwd()))


def evaluate_reversal(
    client: DecisionClient,
    entries: List[MemoryEntry],
    truth_latest: Dict[str, str],
    *,
    temporal_mode: str,
    prior_weight: float = 1.0,
    keep_threshold: float = 0.4,
    batch_size: int = 1,
    symmetric: bool = False,
) -> Dict[str, Any]:
    """指定モードで逆順到着コーパスをキュレーションし、真の最新版保持率を測る。"""
    t0 = time.perf_counter()
    res = curate_memory(
        client,
        entries,
        keep_threshold=keep_threshold,
        batch_size=batch_size,
        symmetric_eval=symmetric,
        stage3_temporal_mode=temporal_mode,
        temporal_prior_weight=prior_weight,
        max_api_calls=300,
    )
    wall_s = round(time.perf_counter() - t0, 2)
    kept = {d.entry_id for d in res.manifest.decisions if d.action == "keep"}
    per_topic = {}
    hits = 0
    for topic, latest_id in truth_latest.items():
        ok = latest_id in kept
        hits += int(ok)
        per_topic[topic] = {"expected_latest": latest_id, "kept_expected": ok}
    return {
        "temporal_mode": temporal_mode,
        "temporal_prior_weight": prior_weight if temporal_mode == "prompt_prior" else 0.0,
        "n_topics": len(truth_latest),
        "latest_correct": hits,
        "latest_accuracy": round(hits / max(1, len(truth_latest)), 4),
        "kept_total": len(kept),
        "stage2_api_calls": res.stats["stage2_api_calls"],
        "stage3_api_calls": res.stats["stage3_local_api_calls"],
        "wall_s": wall_s,
        "per_topic": per_topic,
    }


def main(argv: List[str] | None = None) -> int:
    """CLI エントリーポイント。"""
    parser = argparse.ArgumentParser(description="Retroactive-import (reversed arrival) Stage 3 test")
    parser.add_argument("--provider", choices=["mock", "rule", "systemone", "gemini"], default="systemone")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--keep-threshold", type=float, default=0.4)
    parser.add_argument("--batch-size", type=int, default=1)
    parser.add_argument("--symmetric", action="store_true", help="Stage 3 の両方向評価を有効化")
    parser.add_argument("--out", type=Path, default=Path("experiments/stage3_temporal_reversal_results.json"))
    args = parser.parse_args(argv)

    entries, truth_latest = build_reversed_arrival_entries(seed=args.seed)
    client = build_client(args.provider)

    arms = [
        ("content_only", 0.0),
        ("prompt", 0.0),
        ("prompt_prior", 0.5),
        ("prompt_prior", 1.0),
        ("prompt_prior", 2.0),
        ("metadata_only", 0.0),
    ]
    rows: List[Dict[str, Any]] = []
    for mode, weight in arms:
        row = evaluate_reversal(
            client,
            entries,
            truth_latest,
            temporal_mode=mode,
            prior_weight=weight,
            keep_threshold=args.keep_threshold,
            batch_size=args.batch_size,
            symmetric=args.symmetric,
        )
        print(
            json.dumps(
                {k: v for k, v in row.items() if k != "per_topic"},
                ensure_ascii=False,
            ),
            flush=True,
        )
        rows.append(row)

    payload = {
        "provider": args.provider,
        "seed": args.seed,
        "symmetric": args.symmetric,
        "n_entries": len(entries),
        "n_topics": len(truth_latest),
        "rows": rows,
    }
    args.out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
