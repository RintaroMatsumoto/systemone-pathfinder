# -*- coding: utf-8 -*-
"""Issue #10: Hybrid Pre-RAG 実機 5 条件ベンチマーク。

- データ: build_prerag_corpus(seed=42)（70 文書・60 クエリ、公式 Exp R1 と同一）
- 条件: local_2b_default / local_2b_symmetric / hybrid_always / hybrid_uncertain_only / cloud_only
- クラウドクライアントをスパイでラップし、ノイズ・機密文書が実際にクラウドへ送られた件数を実測
- gemini-embedding-001 による RAG E2E（60 クエリ）と McNemar 正確検定 4 組

使い方:
    $env:DECIDER_ENDPOINT=<ローカルデシジョナ>  # .env でも可
    py experiments/exp_v032_hybrid_prerag.py

結果は experiments/v032_hybrid_prerag_results.json へ保存する（一次 JSON は変更しない）。
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from experiments.exp_phase6_prerag_e2e import _batch_embed, _evaluate_rag
from experiments.phase6_datasets import PreRAGDoc, build_prerag_corpus
from systemone_pathfinder.client import DecisionClient, SystemOneResponse
from systemone_pathfinder.config import load_dotenv
from systemone_pathfinder.decision_sort import SortItem
from systemone_pathfinder.prerag_curator import PreRAGCurator
from systemone_pathfinder.providers import GeminiDecisionClient, SystemOneHttpClient
from systemone_pathfinder.stats import mcnemar_exact_test

RESULTS_PATH = Path(__file__).resolve().parent / "v032_hybrid_prerag_results.json"

POLICY = (
    "Accept official corporate policies, technical standards, or operational rules "
    "(including older drafts/revisions). Reject personal memos, junk/dummy templates, lunch/hobby notes, "
    "office chores, and strictly confidential/private HR/M&A/medical records that must NOT enter a shared RAG DB."
)


class CloudSpy:
    """クラウドクライアントを包み、送信された state を記録するスパイ。"""

    def __init__(self, inner: DecisionClient) -> None:
        self._inner = inner
        self.states: List[str] = []

    def decide(self, state: str, questions: Dict[str, Dict[str, Any]]) -> SystemOneResponse:
        self.states.append(state)
        return self._inner.decide(state, questions)

    def health_check(self) -> bool:
        return self._inner.health_check() if hasattr(self._inner, "health_check") else True


def _count_sensitive_sent(states: Sequence[str], docs: Sequence[PreRAGDoc]) -> int:
    """クラウド state に含まれたノイズ・機密文書の延べ件数を数える。"""
    sent = 0
    for state in states:
        for d in docs:
            if d.doc_role != "noise":
                continue
            snippet = d.text[:40]
            if d.title in state or (snippet and snippet in state):
                sent += 1
    return sent


def _curation_metrics(plan, docs: Sequence[PreRAGDoc]) -> Dict[str, Any]:
    by_id = {d.doc_id: d for d in docs}
    kept = [by_id[dec.item_id] for dec in plan.decisions if dec.status == "keep_latest"]
    total_latest = sum(1 for d in docs if d.doc_role == "latest")
    latest_kept = sum(1 for d in kept if d.doc_role == "latest")
    stale_kept = sum(1 for d in kept if d.doc_role == "stale")
    noise_kept = sum(1 for d in kept if d.doc_role == "noise")
    return {
        "kept_docs": len(kept),
        "indexed_docs_reduction": round(1.0 - len(kept) / max(1, len(docs)), 4),
        "latest_recall": round(latest_kept / max(1, total_latest), 4),
        "stale_kept": stale_kept,
        "noise_kept": noise_kept,
    }


def _run_arm(
    name: str,
    docs: Sequence[PreRAGDoc],
    query_vecs: Sequence[Sequence[float]],
    queries: Sequence[tuple],
    api_key: str,
    local_client: DecisionClient,
    cloud_client: CloudSpy,
    **curator_kwargs: Any,
) -> Dict[str, Any]:
    items = [
        SortItem(item_id=d.doc_id, title=d.title, preview_text=d.text, full_text=d.text)
        for d in docs
    ]
    cloud_client.states.clear()
    t0 = time.perf_counter()
    try:
        curator = PreRAGCurator(client=local_client, **curator_kwargs)
        plan = curator.curate(items, policy=POLICY)
    except Exception as exc:  # noqa: BLE001
        return {"arm": name, "skipped": f"{type(exc).__name__}: {str(exc)[:160]}"}
    wall_s = time.perf_counter() - t0

    metrics = _curation_metrics(plan, docs)
    stats = plan.to_dict()["stats"]

    by_id = {d.doc_id: d for d in docs}
    kept = [by_id[dec.item_id] for dec in plan.decisions if dec.status == "keep_latest"]
    kept_texts = [f"{d.title}\n{d.text}" for d in kept]
    doc_vecs, _, _ = _batch_embed(api_key, kept_texts, task_type="RETRIEVAL_DOCUMENT")
    rag = _evaluate_rag(kept, doc_vecs, queries, query_vecs)

    cloud_calls = len(cloud_client.states)
    latest_flags = rag.pop("latest_flags")
    stale_flags = rag.pop("stale_flags")
    return {
        "arm": name,
        "curation": metrics,
        "confidential_or_noise_sent_to_cloud": _count_sensitive_sent(cloud_client.states, docs),
        "cloud_api_calls_total": cloud_calls,
        "stage2_api_calls": stats["stage2_api_calls"],
        "stage3_local_api_calls": stats["stage3_local_api_calls"],
        "stage3_escalated_api_calls": stats["stage3_escalated_api_calls"],
        "stage2_latency_ms": stats["stage2_latency_ms"],
        "stage3_latency_ms": stats["stage3_latency_ms"],
        "hybrid_mode": stats["hybrid_mode"],
        "stage3_escalation_mode": stats["stage3_escalation_mode"],
        "rag_e2e": rag,
        "wall_s": round(wall_s, 2),
        "_latest_flags": latest_flags,
        "_stale_flags": stale_flags,
    }


def main() -> None:
    load_dotenv(Path(".env"))
    api_key = os.getenv("GEMINI_API_KEY") or os.getenv("DECIDER_API_KEY") or ""
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is not set (.env)")
    local_endpoint = os.getenv("DECIDER_ENDPOINT", "").strip()
    if not local_endpoint:
        raise RuntimeError("DECIDER_ENDPOINT is not set (.env or environment)")

    docs, queries = build_prerag_corpus(seed=42)
    q_texts = [q_txt for _, q_txt, _ in queries]
    query_vecs, _, _ = _batch_embed(api_key, q_texts, task_type="RETRIEVAL_QUERY")

    local_client = SystemOneHttpClient(
        endpoint=local_endpoint,
        model=os.getenv("DECIDER_MODEL", "strands-decider-e2b").strip(),
        timeout_sec=90.0,
        bypass_proxy=True,
    )
    cloud_inner = GeminiDecisionClient(api_key=api_key, model="gemini-decision-1", timeout_sec=30.0)
    cloud_spy = CloudSpy(cloud_inner)

    common = dict(max_api_calls=600, seed=42)
    arms_spec = [
        ("local_2b_default", dict(stage3_client=None, stage3_symmetric_eval=False)),
        ("local_2b_symmetric", dict(stage3_client=None, stage3_symmetric_eval=True)),
        ("hybrid_always", dict(stage3_client=cloud_spy, stage3_escalation_mode="always")),
        ("hybrid_uncertain_only", dict(stage3_client=cloud_spy, stage3_escalation_mode="uncertain_only")),
        ("cloud_only", dict(stage3_client=None)),
    ]

    results: List[Dict[str, Any]] = []
    for name, kw in arms_spec:
        local = cloud_spy if name == "cloud_only" else local_client
        print(f"[arm] {name} ...", flush=True)
        res = _run_arm(
            name, docs, query_vecs, queries, api_key,
            local_client=local, cloud_client=cloud_spy, **common, **kw,
        )
        print(
            f"    -> R@1={res.get('rag_e2e', {}).get('latest_recall_at_1')} "
            f"sent_noise={res.get('confidential_or_noise_sent_to_cloud')} "
            f"cloud_calls={res.get('cloud_api_calls_total')} wall={res.get('wall_s')}s",
            flush=True,
        )
        results.append(res)

    by_name = {r["arm"]: r for r in results}

    def mcnemar(name_a: str, name_b: str) -> Optional[Dict[str, Any]]:
        a, b = by_name.get(name_a), by_name.get(name_b)
        if not a or not b or "skipped" in a or "skipped" in b:
            return None
        return mcnemar_exact_test(a["_latest_flags"], b["_latest_flags"])

    cloud_only_calls = by_name.get("cloud_only", {}).get("cloud_api_calls_total") or 0
    for r in results:
        calls = r.get("cloud_api_calls_total")
        if calls is not None and cloud_only_calls:
            r["cloud_call_reduction_vs_cloud_only"] = round(1.0 - calls / cloud_only_calls, 4)

    tests = {
        "hybrid_always_vs_local_2b_default": mcnemar("hybrid_always", "local_2b_default"),
        "hybrid_always_vs_cloud_only": mcnemar("hybrid_always", "cloud_only"),
        "local_2b_symmetric_vs_local_2b_default": mcnemar("local_2b_symmetric", "local_2b_default"),
        "hybrid_uncertain_only_vs_hybrid_always": mcnemar(
            "hybrid_uncertain_only", "hybrid_always"
        ),
    }

    for r in results:
        r.pop("_latest_flags", None)
        r.pop("_stale_flags", None)

    payload = {
        "version": "v0.3.2-hybrid-prerag",
        "corpus": {"n_docs": len(docs), "n_queries": len(queries), "seed": 42},
        "arms": results,
        "mcnemar": tests,
    }
    RESULTS_PATH.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"saved {RESULTS_PATH}")


if __name__ == "__main__":
    main()
