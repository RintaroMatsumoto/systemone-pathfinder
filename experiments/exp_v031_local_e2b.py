# -*- coding: utf-8 -*-
"""Issue #7: local strands-decider-e2b re-run (System 1 arms only).

The full Phase 6-R harness also needs Gemini (embeddings / LLM baselines).
This script runs only the System 1 arms with the endpoint from the environment
(.env or DECIDER_ENDPOINT) - never a hardcoded IP.
"""
import json
import os
import random
import tempfile
import time
from pathlib import Path

from systemone_pathfinder.client import SystemOneHttpClient
from systemone_pathfinder.config import load_dotenv
from systemone_pathfinder.decision_filing import DecisionFiler, FolderTreeAdapter
from systemone_pathfinder.decision_sort import DecisionSorter, SortItem, kendall_tau, spearman_rho
from systemone_pathfinder.prerag_curator import PreRAGCurator

from experiments.exp_phase6_filing_real import _eval_filer_plan
from experiments.phase6_datasets import (
    build_filing_filesystem_dataset,
    build_prerag_corpus,
    build_task_t1_dataset,
    build_task_t2_dataset,
)

OUT = Path(__file__).resolve().parent / "phase6_local_e2b_results.json"

SORT_TASKS = [
    (
        "T1",
        build_task_t1_dataset,
        "chronological order by date, oldest first",
        "chronological order by date / 日付の古い順",
    ),
    (
        "T2",
        build_task_t2_dataset,
        "logical order of the revision history, first draft to latest",
        "logical order of the revision history / 改訂の初版から最新版の順",
    ),
]


def main() -> None:
    load_dotenv(Path(".env"))
    endpoint = os.getenv("DECIDER_ENDPOINT", "").strip()
    model = os.getenv("DECIDER_MODEL", "strands-decider-e2b").strip()
    if not endpoint:
        raise RuntimeError("DECIDER_ENDPOINT is not set (.env or environment)")
    client = SystemOneHttpClient(endpoint=endpoint, model=model, timeout_sec=60.0)

    res: dict = {"meta": {"endpoint": "<configured-via-env>", "model": model, "cost_usd": 0.0}}

    sort_res = res["exp_s1_s2"] = {}
    for task, builder, crit_en, crit_bi in SORT_TASKS:
        items, true_order = builder(seed=42)
        for lang, crit in (("en", crit_en), ("bilingual", crit_bi)):
            sorter = DecisionSorter(client=client, max_api_calls=400, seed=42)
            t0 = time.time()
            plan = sorter.sort(items, criterion=crit)
            sort_res[f"{task}_{lang}"] = {
                "tau": round(kendall_tau(true_order, plan.ordered_ids), 4),
                "rho": round(spearman_rho(true_order, plan.ordered_ids), 4),
                "wall_s": round(time.time() - t0, 2),
                "api_calls": plan.api_calls,
            }
            print("SORT", task, lang, sort_res[f"{task}_{lang}"], flush=True)

    filing_res = res["exp_f1_temp_sweep"] = {}
    with tempfile.TemporaryDirectory() as td:
        root_path, id_items, id_truth, ood_items, _ = build_filing_filesystem_dataset(Path(td), seed=42)
        all_items = list(id_items) + list(ood_items)
        random.Random(42).shuffle(all_items)
        adapter = FolderTreeAdapter.from_filesystem(root_path, view_mode="view_b_folder_summary")
        for temp in (1.0, 1.5, 2.0, 2.5):
            filer = DecisionFiler(
                client,
                adapter,
                top_m=3,
                tau_accept=0.60,
                tau_reject=0.40,
                membership_temperature=temp,
                max_api_calls=1500,
                batch_layer_b=True,
            )
            t0 = time.time()
            plan = filer.file_items(
                all_items,
                root_id=str(root_path),
                criterion="Organize corporate documents by department and topic",
            )
            ev = _eval_filer_plan(plan, all_items, id_truth)
            filing_res[f"T_{temp}"] = {
                "id_accuracy": round(ev["id_accuracy"], 4),
                "ood_false_assignment_rate": round(ev["ood_false_assignment_rate"], 4),
                "ood_recall": round(ev["ood_recall"], 4),
                "api_calls": ev["api_calls"],
                "per_item_ms": round(ev["per_item_ms"], 1),
                "wall_s": round(time.time() - t0, 2),
                "meets_target": ev["id_accuracy"] >= 0.80 and ev["ood_false_assignment_rate"] <= 0.05,
            }
            print("FILING", temp, filing_res[f"T_{temp}"], flush=True)

    docs, _queries = build_prerag_corpus(seed=42)
    items = [
        SortItem(item_id=d.doc_id, title=d.title, preview_text=d.text, full_text=d.text)
        for d in docs
    ]
    curator = PreRAGCurator(client=client, max_api_calls=300, seed=42)
    t0 = time.time()
    plan = curator.curate(
        items,
        policy=(
            "Accept official corporate policies, technical specs, guides, or operational rules. "
            "Reject personal memos, junk/blank templates, office chores, and strictly confidential records."
        ),
    )
    d = plan.to_dict()
    stale_ids = {doc.doc_id for doc in docs if doc.doc_role == "stale"}
    latest_ids = {doc.doc_id for doc in docs if doc.doc_role == "latest"}
    kept = {m["item_id"] for m in d.get("manifest", []) if m.get("status") == "keep_latest"}
    res["exp_r1"] = {
        "n_docs": len(docs),
        "kept_latest": len(kept),
        "latest_recall": round(len(kept & latest_ids) / max(1, len(latest_ids)), 4),
        "stale_kept": len(kept & stale_ids),
        "stale_reduction": round(1 - len(kept & stale_ids) / max(1, len(stale_ids)), 4),
        "indexed_docs_reduction": round(1 - len(kept) / max(1, len(docs)), 4),
        "api_calls": d.get("stats", {}).get("api_calls"),
        "wall_s": round(time.time() - t0, 2),
    }
    print("R1", res["exp_r1"], flush=True)

    OUT.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    print("saved", OUT)


if __name__ == "__main__":
    main()
