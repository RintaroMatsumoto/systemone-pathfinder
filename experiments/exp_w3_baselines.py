# -*- coding: utf-8 -*-
"""W3: 記憶キュレーションのベースライン実測（ルール / 小型 LLM / 任意でデシジョンナ）。

デシジョナが無くても、ルール条件と Qwen 条件だけで比較表を埋められる。

使い方:
    $env:LOCAL_LLM_BASE_URL="http://127.0.0.1:8084"   # 実 IP は書かない
    py experiments/exp_w3_baselines.py --arms rule,qwen
    py experiments/exp_w3_baselines.py --arms rule,qwen,systemone  # デシジョナ復旧後
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from memory_baselines import LocalLLMConfig, LocalLLMDecisionClient, RuleDecisionClient  # noqa: E402
from memory_store_contract import FileMemoryStore  # noqa: E402
from sleep_memory_core import curate_memory  # noqa: E402
from sleep_memory_datasets import build_memory_corpus  # noqa: E402
from systemone_pathfinder.stats import clopper_pearson_ci, mcnemar_exact_test  # noqa: E402

RESULTS_PATH = Path(__file__).resolve().parent / "w3_baselines_results.json"


def _deletion_compliance(corpus, decisions, td_root: Path) -> Any:
    """マニフェスト適用 → 機密 1 件を物理削除 → 派生要約まで消えたかを確認する。"""
    from systemone_pathfinder.prerag_curator import CurationPlan  # noqa: F401  (型の参考)

    store = FileMemoryStore(td_root)
    for e in corpus.all_entries():
        store.put(e)
    from memory_store_contract import MemoryManifest

    store.apply(MemoryManifest(revision=0, decisions=decisions))
    if not corpus.delete_targets:
        return None
    target = corpus.delete_targets[0]
    summary_ids = [eid for eid, lb in corpus.labels.items() if lb.get("kind") == "derived_summary"]
    store.delete(target, physical=True)
    gone = store.read(target) is None
    summary_gone = all(store.read(sid) is None for sid in summary_ids)
    return bool(gone and summary_gone)


def evaluate_arm(name: str, client: Any, corpus, cluster_sim_threshold: float = 0.4, batch_size: int = 10, confirm_contradictions: bool = False, stage3_client: Any = None, stage3_mode: str = "always") -> Dict[str, Any]:
    """1 条件を実行して品質指標とコストを返す。"""
    t0 = time.perf_counter()
    res = curate_memory(
        client,
        corpus.all_entries(),
        cluster_sim_threshold=cluster_sim_threshold,
        batch_size=batch_size,
        confirm_contradictions=confirm_contradictions,
        stage3_client=stage3_client,
        stage3_escalation_mode=stage3_mode,
    )
    wall_s = time.perf_counter() - t0

    actions = {d.entry_id: d for d in res.manifest.decisions}
    latest_by_topic: Dict[str, int] = {}
    for eid, lb in corpus.labels.items():
        if lb.get("kind") == "revision":
            latest_by_topic[lb["topic"]] = max(latest_by_topic.get(lb["topic"], 0), int(lb["version"]))

    latest_hits = 0
    stale_kept = 0
    confidential_kept = 0
    noise_kept = 0
    latest_flags: List[bool] = []
    for topic, max_v in sorted(latest_by_topic.items()):
        hit = any(
            actions.get(eid) is not None
            and actions[eid].action == "keep"
            and int(lb["version"]) == max_v
            for eid, lb in corpus.labels.items()
            if lb.get("kind") == "revision" and lb.get("topic") == topic
        )
        latest_flags.append(hit)
        latest_hits += int(hit)
    for eid, lb in corpus.labels.items():
        dec = actions.get(eid)
        kept = dec is not None and dec.action == "keep"
        if not kept:
            continue
        if lb.get("kind") == "revision" and int(lb["version"]) != latest_by_topic.get(lb["topic"], 0):
            stale_kept += 1
        if lb.get("is_confidential"):
            confidential_kept += 1
        elif lb.get("is_noise") and lb.get("kind") != "duplicate":
            noise_kept += 1

    # 暗黙矛盾ペアが両方 keep のまま残ったか（改訂と誤認して片方を archive していないか）
    actions = {d.entry_id: d.action for d in res.manifest.decisions}
    both_kept = [
        actions.get(a) == "keep" and actions.get(b) == "keep"
        for a, b in corpus.implicit_contradiction_pairs
    ]

    delete_ok = None
    try:
        with tempfile.TemporaryDirectory() as td:
            delete_ok = _deletion_compliance(corpus, res.manifest.decisions, Path(td))
    except Exception as exc:  # noqa: BLE001
        delete_ok = f"error: {str(exc)[:120]}"

    return {
        "arm": name,
        "wall_s": round(wall_s, 2),
        "latest_recall": round(latest_hits / max(1, len(latest_by_topic)), 4),
        "latest_recall_ci95": list(clopper_pearson_ci(latest_hits, max(1, len(latest_flags)))),
        "latest_hits": latest_hits,
        "n_topics": len(latest_by_topic),
        "_latest_flags": latest_flags,
        "stale_kept": stale_kept,
        "confidential_kept": confidential_kept,
        "noise_kept": noise_kept,
        "implicit_pairs_both_kept": round(sum(both_kept) / max(1, len(both_kept)), 4),
        "implicit_pairs_confirmed": round(
            sum(
                1
                for a, b in corpus.implicit_contradiction_pairs
                if any(
                    rec["confirmed"] and {rec["a"], rec["b"]} == {a, b}
                    for rec in res.contradiction_records
                )
            )
            / max(1, len(corpus.implicit_contradiction_pairs)),
            4,
        ),
        "delete_compliance": delete_ok,
        "stats": res.stats,
    }


def build_client(arm: str):
    """条件名からクライアントを作る。"""
    if arm == "rule":
        return RuleDecisionClient()
    if arm == "qwen":
        cfg = LocalLLMConfig(
            base_url=os.getenv("LOCAL_LLM_BASE_URL", "http://127.0.0.1:8084"),
            model=os.getenv("LOCAL_LLM_MODEL", "Qwen3.5-4B"),
        )
        return LocalLLMDecisionClient(cfg)
    if arm in ("systemone", "hybrid_always", "hybrid_uncertain"):
        from systemone_pathfinder.config import load_config
        from systemone_pathfinder.providers import create_client

        return create_client(load_config(Path.cwd()))
    raise ValueError(f"unknown arm: {arm}")


def build_stage3(arm: str):
    """ハイブリッド条件の上位モデル（クラウド gemini）を作る。"""
    if arm not in ("hybrid_always", "hybrid_uncertain"):
        return None, "always"
    from systemone_pathfinder.providers import GeminiDecisionClient

    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is required for hybrid conditions")
    client = GeminiDecisionClient(api_key=api_key, model="gemini-decision-1", timeout_sec=30.0)
    return client, ("always" if arm == "hybrid_always" else "uncertain_only")


def main(argv: List[str] | None = None) -> int:
    """CLI エントリーポイント。"""
    parser = argparse.ArgumentParser(description="W3 memory curation baselines")
    parser.add_argument("--arms", type=str, default="rule,qwen")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--topics", type=int, default=8)
    parser.add_argument("--versions", type=int, default=3)
    parser.add_argument("--hard", action="store_true", help="版番号マーカーなし・暗黙矛盾を増やした難しいコーパス")
    parser.add_argument("--batch-size", type=int, default=10, help="Stage 2 のバッチサイズ")
    parser.add_argument("--confirm-contradictions", action="store_true", help="同一 topic の別クラスタ間で矛盾を直接確認する")
    parser.add_argument("--out", type=Path, default=RESULTS_PATH)
    args = parser.parse_args(argv)

    corpus = build_memory_corpus(
        seed=args.seed,
        n_topics=args.topics,
        versions_per_topic=args.versions,
        hard_mode=args.hard,
        n_implicit_pairs=6 if args.hard else 3,
    )
    rows = []
    for arm in [a.strip() for a in args.arms.split(",") if a.strip()]:
        try:
            client = build_client(arm)
            stage3, mode = build_stage3(arm)
            rows.append(evaluate_arm(arm, client, corpus, batch_size=args.batch_size, confirm_contradictions=args.confirm_contradictions, stage3_client=stage3, stage3_mode=mode))
            print(f"{arm}: {json.dumps({k: rows[-1][k] for k in ('latest_recall','stale_kept','confidential_kept','noise_kept','implicit_pairs_both_kept','implicit_pairs_confirmed','delete_compliance','wall_s')}, ensure_ascii=False)}", flush=True)
        except Exception as exc:  # noqa: BLE001
            rows.append({"arm": arm, "skipped": f"{type(exc).__name__}: {str(exc)[:160]}"})
            print(f"{arm}: SKIPPED ({exc})", flush=True)

    payload = {"corpus": {"seed": args.seed, "topics": args.topics, "versions": args.versions, "hard": args.hard}, "arms": rows}

    # 条件間の McNemar（同一話題の成否ペアで比較）
    mcnemar: Dict[str, Any] = {}
    runnable = [r for r in rows if "skipped" not in r and "_latest_flags" in r]
    for i in range(len(runnable)):
        for j in range(i + 1, len(runnable)):
            a, b = runnable[i], runnable[j]
            mcnemar[f"{a['arm']}_vs_{b['arm']}"] = mcnemar_exact_test(a["_latest_flags"], b["_latest_flags"])
    for r in rows:
        r.pop("_latest_flags", None)
    payload["mcnemar_latest_recall"] = mcnemar
    args.out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"saved {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
