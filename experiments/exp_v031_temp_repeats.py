# -*- coding: utf-8 -*-
"""Issue #7 follow-up: repeat the membership-temperature sweep to check reproducibility."""
import json
import os
import random
import statistics
import tempfile
import time
from math import comb
from pathlib import Path

from systemone_pathfinder.client import SystemOneHttpClient
from systemone_pathfinder.config import load_dotenv
from systemone_pathfinder.decision_filing import DecisionFiler, FolderTreeAdapter

from experiments.exp_phase6_filing_real import _eval_filer_plan
from experiments.phase6_datasets import build_filing_filesystem_dataset

OUT = Path(__file__).resolve().parent / "v031_temp_sweep_repeats.json"
REPEATS = 3
TEMPS = (1.0, 2.5)


def main() -> None:
    load_dotenv(Path(".env"))
    endpoint = os.getenv("DECIDER_ENDPOINT", "").strip()
    model = os.getenv("DECIDER_MODEL", "strands-decider-e2b").strip()
    if not endpoint:
        raise RuntimeError("DECIDER_ENDPOINT is not set")
    client = SystemOneHttpClient(endpoint=endpoint, model=model, timeout_sec=60.0)

    rows = []
    extra_id_per_leaf = int(os.getenv("EXTRA_ID_PER_LEAF", "0"))
    with tempfile.TemporaryDirectory() as td:
        root_path, id_items, id_truth, ood_items, _ = build_filing_filesystem_dataset(
            Path(td), seed=42, extra_id_per_leaf=extra_id_per_leaf
        )
        all_items = list(id_items) + list(ood_items)
        random.Random(42).shuffle(all_items)
        for rep in range(1, REPEATS + 1):
            for temp in TEMPS:
                adapter = FolderTreeAdapter.from_filesystem(root_path, view_mode="view_b_folder_summary")
                filer = DecisionFiler(
                    client, adapter, top_m=3, tau_accept=0.60, tau_reject=0.40,
                    membership_temperature=temp, max_api_calls=1500, batch_layer_b=True,
                )
                t0 = time.time()
                plan = filer.file_items(
                    all_items, root_id=str(root_path),
                    criterion="Organize corporate documents by department and topic",
                )
                ev = _eval_filer_plan(plan, all_items, id_truth)
                flags_by_item = {
                    act.source_id: flag
                    for act, flag in zip(
                        [a for a in plan.actions if a.source_id in id_truth], ev["id_flags"]
                    )
                }
                row = {"repeat": rep, "T": temp,
                       "id_accuracy": round(ev["id_accuracy"], 4),
                       "ood_false_assignment_rate": round(ev["ood_false_assignment_rate"], 4),
                       "api_calls": ev["api_calls"], "wall_s": round(time.time() - t0, 2),
                       "id_flags_by_item": flags_by_item}
                rows.append(row)
                print("REP", rep, "T", temp, row["id_accuracy"], row["ood_false_assignment_rate"],
                      row["api_calls"], row["wall_s"], flush=True)

    summary = {}
    for temp in TEMPS:
        accs = [r["id_accuracy"] for r in rows if r["T"] == temp]
        fars = [r["ood_false_assignment_rate"] for r in rows if r["T"] == temp]
        summary[f"T_{temp}"] = {
            "id_accuracy_mean": round(statistics.mean(accs), 4),
            "id_accuracy_sd": round(statistics.pstdev(accs), 4),
            "ood_far_mean": round(statistics.mean(fars), 4),
            "n": len(accs),
        }
    deltas = []
    for rep in range(1, REPEATS + 1):
        a = [r["id_accuracy"] for r in rows if r["repeat"] == rep and r["T"] == 1.0][0]
        b = [r["id_accuracy"] for r in rows if r["repeat"] == rep and r["T"] == 2.5][0]
        deltas.append(round(b - a, 4))
    summary["paired_delta_T2.5_minus_T1.0"] = {
        "per_repeat": deltas,
        "mean": round(statistics.mean(deltas), 4) if deltas else None,
    }

    def mcnemar_exact(b: int, c: int) -> float:
        n = b + c
        if n == 0:
            return 1.0
        k = min(b, c)
        return min(1.0, 2 * sum(comb(n, i) for i in range(k + 1)) * (0.5 ** n))

    mcnemar = []
    for rep in range(1, REPEATS + 1):
        f1 = [r for r in rows if r["repeat"] == rep and r["T"] == 1.0][0]["id_flags_by_item"]
        f2 = [r for r in rows if r["repeat"] == rep and r["T"] == 2.5][0]["id_flags_by_item"]
        b = sum(1 for k, v in f1.items() if not v and f2.get(k))
        c = sum(1 for k, v in f1.items() if v and not f2.get(k))
        mcnemar.append({"repeat": rep, "b_T1_wrong_T25_right": b,
                        "c_T1_right_T25_wrong": c,
                        "p_exact_two_sided": round(mcnemar_exact(b, c), 6)})
    summary["mcnemar_T2.5_vs_T1.0"] = {
        "per_repeat": mcnemar,
        "note": "deterministic decider -> repeats are identical; the same ID items are tested each time, not pooled",
    }
    OUT.write_text(json.dumps({"meta": {"endpoint": "<configured-via-env>", "model": model, "repeats": REPEATS,
                                         "extra_id_per_leaf": extra_id_per_leaf},
                               "rows": rows, "summary": summary}, ensure_ascii=False, indent=2),
                   encoding="utf-8")
    print("SUMMARY", json.dumps(summary, ensure_ascii=False), flush=True)
    print("saved", OUT)


if __name__ == "__main__":
    main()
