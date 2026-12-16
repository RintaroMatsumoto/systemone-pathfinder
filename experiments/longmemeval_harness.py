# -*- coding: utf-8 -*-
"""M-08: LongMemEval（oracle 版）上での記憶キュレーション評価。

各インスタンスの chat history セッションを記憶エントリとして扱い、
キュレーション（Stage 0/2/クラスタ/3）を適用したうえで、
「答えの根拠セッションが残っているか」を測る（QA 判定は行わない記憶側評価）。

データは experiments/data/longmemeval/ に置く（.gitignore 済み・MIT ライセンス）。

使い方:
    py experiments/longmemeval_harness.py --limit 5 --provider mock
    py experiments/longmemeval_harness.py --limit 10 --provider systemone --batch-size 5
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from memory_store_contract import FileMemoryStore, MemoryEntry  # noqa: E402
from sleep_memory_core import TEMPORAL_MODES, curate_memory  # noqa: E402
from systemone_pathfinder.client import DecisionClient, MockDecisionClient  # noqa: E402

DATA_PATH = Path(__file__).resolve().parent / "data" / "longmemeval" / "longmemeval_oracle.json"
RESULTS_PATH = Path(__file__).resolve().parent / "longmemeval_results.json"

# 会話履歴の記憶キュレーション向け方針（社内文書向けの既定とは別）
CONVERSATIONAL_POLICY = (
    "Keep durable facts, preferences, decisions and project state that the user shared or that "
    "the assistant committed to, including older values that were later updated. "
    "Reject small talk, greetings, boilerplate and strictly confidential records."
)


def load_instances(
    path: Path = DATA_PATH, question_type: Optional[str] = "knowledge-update", limit: int = 5, offset: int = 0
) -> List[Dict[str, Any]]:
    """LongMemEval のインスタンスを読み込む（既定は knowledge-update のみ）。"""
    data = json.loads(path.read_text(encoding="utf-8"))
    if question_type:
        data = [d for d in data if d.get("question_type") == question_type]
    return data[offset : offset + limit]


def instance_to_entries(instance: Dict[str, Any], max_chars: int = 6000) -> List[MemoryEntry]:
    """1 インスタンスのセッションを記憶エントリ列へ変換する。"""
    entries: List[MemoryEntry] = []
    ids = instance.get("haystack_session_ids") or []
    dates = instance.get("haystack_dates") or []
    sessions = instance.get("haystack_sessions") or []
    for sid, date, turns in zip(ids, dates, sessions):
        text = "\n".join(f"{t.get('role', 'user')}: {t.get('content', '')}" for t in turns)[:max_chars]
        entries.append(
            MemoryEntry(
                id=f"ses_{sid}",
                text=text,
                topic="",
                source=sid,
                valid_from=date,
                sensitivity="internal",
            )
        )
    return entries


def _vertex_generate(prompt: str, model: str = "gemini-3.5-flash-lite", max_tokens: int = 512) -> str:
    """Vertex AI（ADC 認証）で 1 回生成する（QA と審判用・モデルは安価なもの）。"""
    project = os.getenv("VERTEX_PROJECT_ID") or os.getenv("GOOGLE_CLOUD_PROJECT")
    if not project:
        raise RuntimeError("VERTEX_PROJECT_ID (or GOOGLE_CLOUD_PROJECT) is required for --qa")
    import shutil

    gcloud = shutil.which("gcloud.cmd") or shutil.which("gcloud") or "gcloud"
    token = subprocess.check_output(
        [gcloud, "auth", "application-default", "print-access-token"], text=True
    ).strip()
    url = (
        f"https://aiplatform.googleapis.com/v1/projects/{project}/locations/global"
        f"/publishers/google/models/{model}:generateContent"
    )
    payload = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.0, "maxOutputTokens": max_tokens},
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "x-goog-user-project": project,
        },
        method="POST",
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for attempt in range(6):
        try:
            with opener.open(req, timeout=120) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            return data["candidates"][0]["content"]["parts"][0]["text"].strip()
        except urllib.error.HTTPError as exc:
            if exc.code != 429 or attempt == 5:
                raise
            wait = 2 ** (attempt + 1)
            print(f"Vertex generate HTTP 429 (attempt {attempt + 1}/6); retrying in {wait}s", flush=True)
            time.sleep(wait)
    raise RuntimeError("unreachable")


def qa_instance(instance: Dict[str, Any], kept_texts: List[str]) -> Dict[str, Any]:
    """残った記憶だけを文脈に回答を生成し、正解と照合（LLM 審判）する。"""
    context = "\n\n".join(kept_texts)[:12000]
    answer = _vertex_generate(
        "You are a memory assistant. Using ONLY the memory below, answer the question "
        "in a short phrase. If the memory does not contain it, say UNKNOWN.\n\n"
        f"Memory:\n{context}\n\nQuestion: {instance.get('question')}\nAnswer:",
        max_tokens=128,
    )
    verdict = _vertex_generate(
        f"Question: {instance.get('question')}\n"
        f"Gold answer: {instance.get('answer')}\n"
        f"Model answer: {answer}\n"
        "Is the model answer correct? It may be phrased differently but must convey the same fact. "
        "If the model answer is UNKNOWN, empty, or does not state the fact, reply NO. "
        "Reply with exactly YES or NO.",
        max_tokens=8,
    )
    return {"qa_answer": answer[:200], "qa_verdict": verdict[:10], "qa_correct": verdict.strip().upper().startswith("YES")}


def evaluate_instance(
    client: DecisionClient,
    instance: Dict[str, Any],
    batch_size: int = 5,
    cluster_sim_threshold: float = 0.3,
    policy: str = CONVERSATIONAL_POLICY,
    keep_threshold: float = 0.55,
    symmetric: bool = False,
    stage3_client: Optional[DecisionClient] = None,
    stage3_escalation_mode: str = "always",
    escalation_curl_threshold: float = 0.15,
    escalation_score_margin: float = 0.5,
    temporal_mode: str = "content_only",
    temporal_prior_weight: float = 1.0,
) -> Dict[str, Any]:
    """1 インスタンスをキュレーションし、根拠セッションの保持率を返す。"""
    entries = instance_to_entries(instance)
    t0 = time.perf_counter()
    res = curate_memory(
        client,
        entries,
        policy=policy,
        keep_threshold=keep_threshold,
        cluster_sim_threshold=cluster_sim_threshold,
        batch_size=batch_size,
        max_api_calls=400,
        symmetric_eval=symmetric,
        stage3_client=stage3_client,
        stage3_escalation_mode=stage3_escalation_mode,
        escalation_curl_threshold=escalation_curl_threshold,
        escalation_score_margin=escalation_score_margin,
        stage3_temporal_mode=temporal_mode,
        temporal_prior_weight=temporal_prior_weight,
    )
    wall_s = time.perf_counter() - t0

    actions = {d.entry_id: d for d in res.manifest.decisions}
    kept = {d.entry_id for d in res.manifest.decisions if d.action == "keep"}
    evidence = [f"ses_{sid}" for sid in (instance.get("answer_session_ids") or [])]
    by_id = {e.id: e for e in entries}
    kept_evidence = [
        eid for eid in evidence if eid in by_id and eid in kept
    ]
    # 根拠セッションのうち最も新しいものが残っているか（知識更新では最新版が答え）
    date_by_entry = {e.id: (e.valid_from or "") for e in entries}
    latest_evidence = (
        max(evidence, key=lambda eid: date_by_entry.get(eid, "")) if evidence else None
    )

    return {
        "question_id": instance.get("question_id"),
        "question_type": instance.get("question_type"),
        "sessions": len(entries),
        "kept": len(kept),
        "reduction_ratio": round(1.0 - len(kept) / max(1, len(entries)), 4),
        "evidence_sessions": len(evidence),
        "evidence_kept": len(kept_evidence),
        "evidence_kept_rate": round(len(kept_evidence) / max(1, len(evidence)), 4),
        "latest_evidence_kept": bool(latest_evidence and latest_evidence in kept),
        "kept_ids": sorted(kept),
        "evidence_decisions": [
            {
                "id": eid,
                "action": actions[eid].action if eid in actions else "not_curated",
                "reason": res.reasons.get(eid, ""),
            }
            for eid in evidence
        ],
        "api_calls": res.stats["stage2_api_calls"] + res.stats["stage3_local_api_calls"] + res.stats["stage3_escalated_api_calls"],
        "stage2_api_calls": res.stats["stage2_api_calls"],
        "stage3_local_api_calls": res.stats["stage3_local_api_calls"],
        "stage3_escalated_api_calls": res.stats["stage3_escalated_api_calls"],
        "stage3_escalated_clusters": res.stats["stage3_escalated_clusters"],
        "wall_s": round(wall_s, 2),
    }


def build_client(provider: str) -> DecisionClient:
    """プロバイダ名からクライアントを作る。"""
    if provider == "mock":
        return MockDecisionClient()
    if provider == "rule":
        from memory_baselines import RuleDecisionClient

        return RuleDecisionClient()
    from systemone_pathfinder.config import load_config
    from systemone_pathfinder.providers import create_client

    return create_client(load_config(Path.cwd()))


def main(argv: List[str] | None = None) -> int:
    """CLI エントリーポイント。"""
    parser = argparse.ArgumentParser(description="LongMemEval memory-side evaluation")
    parser.add_argument("--provider", choices=["mock", "rule", "systemone", "gemini"], default="mock")
    parser.add_argument("--limit", type=int, default=5)
    parser.add_argument("--batch-size", type=int, default=5)
    parser.add_argument("--question-type", type=str, default="knowledge-update")
    parser.add_argument("--offset", type=int, default=0, help="先頭からスキップする件数（開発/テスト分割用）")
    parser.add_argument("--keep-threshold", type=float, default=0.55)
    parser.add_argument("--symmetric", action="store_true", help="Stage 3 の両方向評価")
    parser.add_argument("--stage3-provider", choices=["systemone", "gemini", "mock"], default=None, help="ハイブリッド時の上位モデル（DECIDER_STAGE3_* / GEMINI_API_KEY）")
    parser.add_argument("--escalation-mode", choices=["always", "uncertain_only"], default="always")
    parser.add_argument("--escalation-curl-threshold", type=float, default=0.15)
    parser.add_argument("--escalation-score-margin", type=float, default=0.5)
    parser.add_argument("--temporal-mode", choices=list(TEMPORAL_MODES), default="prompt", help="Stage 3 の時間メタデータ連携方式")
    parser.add_argument("--temporal-prior-weight", type=float, default=1.0, help="prompt_prior 時の時間事前ログオッズ重み")
    parser.add_argument("--qa", action="store_true", help="残った記憶から回答を生成し LLM で正誤判定する（要 VERTEX_PROJECT_ID）")
    parser.add_argument("--policy", type=str, default=CONVERSATIONAL_POLICY)
    parser.add_argument("--out", type=Path, default=RESULTS_PATH)
    args = parser.parse_args(argv)

    if not DATA_PATH.exists():
        raise SystemExit(f"dataset not found: {DATA_PATH}")

    client = build_client(args.provider)
    stage3_client = None
    if args.stage3_provider:
        from systemone_pathfinder.config import load_stage3_config
        from systemone_pathfinder.providers import create_client

        cfg3 = load_stage3_config(Path.cwd(), provider_override=args.stage3_provider)
        if cfg3 is None:
            raise SystemExit("stage3 config could not be loaded")
        stage3_client = create_client(cfg3)
    rows = []
    for inst in load_instances(limit=args.limit, question_type=args.question_type or None, offset=args.offset):
        row = evaluate_instance(
            client,
            inst,
            batch_size=args.batch_size,
            policy=args.policy,
            keep_threshold=args.keep_threshold,
            symmetric=args.symmetric,
            stage3_client=stage3_client,
            stage3_escalation_mode=args.escalation_mode,
            escalation_curl_threshold=args.escalation_curl_threshold,
            escalation_score_margin=args.escalation_score_margin,
            temporal_mode=args.temporal_mode,
            temporal_prior_weight=args.temporal_prior_weight,
        )
        if args.qa:
            by_id = {e.id: e for e in instance_to_entries(inst)}
            kept_texts = [by_id[eid].text for eid in row["kept_ids"] if eid in by_id]
            row.update(qa_instance(inst, kept_texts))
        print(json.dumps(row, ensure_ascii=False), flush=True)
        rows.append(row)

    summary = {
        "provider": args.provider,
        "question_type": args.question_type,
        "offset": args.offset,
        "limit": args.limit,
        "keep_threshold": args.keep_threshold,
        "n_instances": len(rows),
        "mean_evidence_kept_rate": round(sum(r["evidence_kept_rate"] for r in rows) / max(1, len(rows)), 4),
        "latest_evidence_kept_rate": round(sum(1 for r in rows if r["latest_evidence_kept"]) / max(1, len(rows)), 4),
        "mean_reduction_ratio": round(sum(r["reduction_ratio"] for r in rows) / max(1, len(rows)), 4),
        "mean_api_calls": round(sum(r["api_calls"] for r in rows) / max(1, len(rows)), 2),
        "mean_wall_s": round(sum(r["wall_s"] for r in rows) / max(1, len(rows)), 2),
        "stage3_provider": args.stage3_provider,
        "escalation_mode": args.escalation_mode if args.stage3_provider else None,
        "temporal_mode": args.temporal_mode,
        "temporal_prior_weight": args.temporal_prior_weight if args.temporal_mode == "prompt_prior" else 0.0,
        "mean_escalated_clusters": round(
            sum(r["stage3_escalated_clusters"] for r in rows) / max(1, len(rows)), 3
        ),
    }
    if args.qa:
        qa_rows = [r for r in rows if "qa_correct" in r]
        summary["qa_accuracy"] = round(sum(1 for r in qa_rows if r["qa_correct"]) / max(1, len(qa_rows)), 4)
    args.out.write_text(
        json.dumps({"summary": summary, "instances": rows}, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
