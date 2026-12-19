# -*- coding: utf-8 -*-
"""条件違いの併用・期間限定例外のメモが「改訂」と誤認されてアーカイブされるかのマイクロ実験。

コメント検証用の小さな合成データ（条件違いの併用 5 ペア + 明示的な改訂 2 ペア）。
既定ではルール条件のみ実行し、GEMINI_API_KEY がある場合だけ gemini-decision-1 も追加で測る。

使い方:
    py experiments/exp_coexist_micro.py
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from memory_baselines import RuleDecisionClient  # noqa: E402
from memory_store_contract import MemoryEntry  # noqa: E402
from sleep_memory_core import _plain_cosine, curate_memory  # noqa: E402

RESULTS_PATH = Path(__file__).resolve().parent / "exp_coexist_micro_results.json"

# (topic, role, memo_a, memo_b)
# role="coexist": 両方残すべきメモ（条件違い・期間限定例外）
# role="revision": 改訂版（a が旧版、b が新版）
PAIRS: List[tuple[str, str, str, str]] = [
    (
        "勤務形態",
        "coexist",
        "平日は東京オフィスに出社して勤務する。",
        "金曜日だけは在宅勤務とし、東京オフィスには出社しない。",
    ),
    (
        "定例ミーティング",
        "coexist",
        "定例ミーティングは毎週月曜日に開催する。",
        "来週だけ定例ミーティングは木曜日に変更する。",
    ),
    (
        "交通費",
        "coexist",
        "交通費の上限は 1 回あたり 3,000 円とする。",
        "深夜・休日の移動に限り交通費の上限は 8,000 円とする。",
    ),
    (
        "パスワード",
        "coexist",
        "パスワードは 12 文字以上とする。",
        "管理者アカウントのパスワードは 16 文字以上とする。",
    ),
    (
        "コアタイム",
        "coexist",
        "コアタイムは 10 時から 15 時とする。",
        "夏季期間（7 月から 8 月）のコアタイムは 9 時から 14 時とする。",
    ),
    (
        "宿泊費",
        "revision",
        "経費精算規程 第1版: 宿泊費の上限は 8,000 円とする。",
        "経費精算規程 第2版: 宿泊費の上限は 12,000 円とする。",
    ),
    (
        "締め日",
        "revision",
        "勤怠管理ルール 第1版: 締め日は毎月 20 日とする。",
        "勤怠管理ルール 第2版: 締め日は毎月 25 日とする。",
    ),
]


def build_entries(with_topic: bool = True) -> List[MemoryEntry]:
    entries: List[MemoryEntry] = []
    for topic, _role, a, b in PAIRS:
        entries.append(MemoryEntry(id=f"{topic}_a", text=a, topic=topic if with_topic else ""))
        entries.append(MemoryEntry(id=f"{topic}_b", text=b, topic=topic if with_topic else ""))
    return entries


def run_condition(
    label: str,
    client: Any,
    *,
    with_topic: bool,
    temporal_mode: str,
    keep_threshold: float,
) -> Dict[str, Any]:
    entries = build_entries(with_topic=with_topic)
    res = curate_memory(
        client,
        entries,
        keep_threshold=keep_threshold,
        batch_size=10,
        stage3_temporal_mode=temporal_mode,
        max_api_calls=1000,
    )
    acts = {d.entry_id: d for d in res.manifest.decisions}
    rows: List[Dict[str, Any]] = []
    for topic, role, a, b in PAIRS:
        da, db = acts[f"{topic}_a"], acts[f"{topic}_b"]
        both_keep = da.action == "keep" and db.action == "keep"
        ok = both_keep if role == "coexist" else (da.action == "archive" and db.action == "keep")
        rows.append(
            {
                "topic": topic,
                "role": role,
                "cosine": round(_plain_cosine(a, b), 3),
                "a_action": da.action,
                "a_superseded_by": da.superseded_by,
                "b_action": db.action,
                "both_keep": both_keep,
                "ok": ok,
            }
        )
    coexist = [r for r in rows if r["role"] == "coexist"]
    revisions = [r for r in rows if r["role"] == "revision"]
    return {
        "label": label,
        "with_topic": with_topic,
        "temporal_mode": temporal_mode,
        "keep_threshold": keep_threshold,
        "stats": {
            k: res.stats[k]
            for k in ("total_input", "kept", "archived", "excluded", "cluster_count")
        },
        "coexist_wrongly_merged": sum(1 for r in coexist if not r["ok"]),
        "coexist_total": len(coexist),
        "revision_ok": sum(1 for r in revisions if r["ok"]),
        "revision_total": len(revisions),
        "rows": rows,
    }


def main() -> int:
    results: List[Dict[str, Any]] = []
    rule = RuleDecisionClient()
    for with_topic in (True, False):
        for mode in ("metadata_only", "content_only"):
            results.append(
                run_condition(
                    "rule",
                    rule,
                    with_topic=with_topic,
                    temporal_mode=mode,
                    keep_threshold=0.55,
                )
            )

    from systemone_pathfinder.config import load_dotenv

    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
    key = os.getenv("GEMINI_API_KEY", "").strip()
    if key:
        from systemone_pathfinder.providers import GeminiDecisionClient

        gemini = GeminiDecisionClient(api_key=key, model="gemini-decision-1", timeout_sec=30.0)
        for thr in (0.55, 0.0):
            results.append(
                run_condition(
                    "gemini-decision-1",
                    gemini,
                    with_topic=True,
                    temporal_mode="metadata_only",
                    keep_threshold=thr,
                )
            )

    payload = {
        "corpus": "coexist micro (5 condition/exception pairs + 2 explicit revision pairs)",
        "conditions": results,
    }
    RESULTS_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    for cond in results:
        print(
            f"{cond['label']} topic={cond['with_topic']} mode={cond['temporal_mode']} "
            f"thr={cond['keep_threshold']}: "
            f"coexist wrong {cond['coexist_wrongly_merged']}/{cond['coexist_total']}, "
            f"revision ok {cond['revision_ok']}/{cond['revision_total']}, "
            f"kept={cond['stats']['kept']} archived={cond['stats']['archived']} "
            f"excluded={cond['stats']['excluded']} clusters={cond['stats']['cluster_count']}"
        )
    print(f"wrote {RESULTS_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
