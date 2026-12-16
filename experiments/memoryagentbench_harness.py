# -*- coding: utf-8 -*-
"""M-09: MemoryAgentBench（Conflict Resolution / FactConsolidation）での記憶キュレーション評価。

各条件の長い事実リストを 1 行 = 1 記憶エントリとして扱い、キュレーション
（Stage 0/2/クラスタ/3）を適用したうえで、「答えを含む最新の事実」が残っているかを測る。
QA 判定（--qa）は残った記憶だけを文脈に Gemini で回答を生成し、正解文字列の包含で採点する。

データは experiments/data/memoryagentbench/ に置く（.gitignore 済み）。

使い方:
    py experiments/memoryagentbench_harness.py --provider rule --sources factconsolidation_sh_6k
    py experiments/memoryagentbench_harness.py --provider gemini --sources factconsolidation_sh_6k --qa
    py experiments/memoryagentbench_harness.py --provider systemone --limit-facts 200
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from memory_store_contract import MemoryEntry  # noqa: E402
from sleep_memory_core import TEMPORAL_MODES, curate_memory  # noqa: E402
from systemone_pathfinder.client import DecisionClient, MockDecisionClient  # noqa: E402

DATA_DIR = Path(__file__).resolve().parent / "data" / "memoryagentbench"
DATA_PATH = DATA_DIR / "data" / "Conflict_Resolution-00000-of-00001.parquet"
RESULTS_PATH = Path(__file__).resolve().parent / "memoryagentbench_results.json"

# 事実リスト向けの方針（会話ログ向けとは別）。古い版も「改訂の検出」に必要なので残す。
FACT_POLICY = (
    "Keep factual statements about entities and relations, including older values that were "
    "later updated (they are needed to detect revisions). Reject small talk, questions, "
    "instructions and boilerplate."
)

_VERBS = (
    " is ", " was ", " were ", " are ", " has ", " had ", " plays ", " played ", " worked ",
    " died ", " founded ", " created ", " married ", " wrote ", " directed ", " educated ",
    " associated ", " located ", " born ", " served ", " became ", " won ", " released ",
    " developed ", " designed ", " composed ", " produced ", " starred ", " received ",
    " holds ", " belongs ",
)


def load_rows(
    path: Path = DATA_PATH, sources: Optional[Sequence[str]] = None, limit: int = 0
) -> List[Dict[str, Any]]:
    """parquet を読み、条件名で絞り込んだ行を返す（limit=0 は全行）。"""
    import pyarrow.parquet as pq

    rows = pq.read_table(path).to_pylist()
    if sources:
        wanted = set(sources)
        rows = [r for r in rows if r["metadata"]["source"] in wanted]
    return rows[:limit] if limit else rows


def parse_facts(context: str) -> List[str]:
    """コンテキストの番号付き事実リストを本文だけの列にする（先頭の見出しは捨てる）。"""
    lines = [ln for ln in context.splitlines() if ln.strip()]
    if lines and not re.match(r"^\d+\.", lines[0]):
        lines = lines[1:]
    return [re.sub(r"^\d+\.\s*", "", ln).strip() for ln in lines]


def subject_key(text: str) -> str:
    """事実文の件名（最初の主語相当）を粗く抽出する。

    短文では文字 n-gram の総当たりが O(n^2) になるため、topic として束ねて
    クラスタリングを話題内に限定する（件名が同じ改訂だけを比較すればよい）。
    """
    low = text.lower()
    cut = None
    for verb in _VERBS:
        idx = low.find(verb)
        if idx > 0 and (cut is None or idx < cut):
            cut = idx
    subj = text[:cut] if cut else text
    subj = re.sub(r"^(the|a|an)\s+", "", subj.strip().lower())
    return subj[:60]


def row_to_entries(row: Dict[str, Any], limit_facts: int = 0) -> List[MemoryEntry]:
    """1 条件の事実リストを記憶エントリ列へ変換する（並び順 = 到着順）。"""
    source = row["metadata"]["source"]
    facts = parse_facts(row["context"])
    if limit_facts:
        facts = facts[:limit_facts]
    return [
        MemoryEntry(
            id=f"fact_{i:05d}",
            text=fact,
            topic=subject_key(fact),
            source=source,
            sensitivity="internal",
        )
        for i, fact in enumerate(facts)
    ]


def _normalize(text: str) -> str:
    """包含判定用の正規化（小文字・記号圧縮・空白圧縮）。"""
    text = text.lower()
    text = re.sub(r"[^\w\s]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def find_evidence_ids(entries: Sequence[MemoryEntry], gold_answers: Sequence[str]) -> List[str]:
    """正解文字列を含む事実の ID を出現順で返す。"""
    golds = [_normalize(g) for g in gold_answers if g]
    hits: List[str] = []
    for e in entries:
        body = _normalize(e.text)
        if any(g and g in body for g in golds):
            hits.append(e.id)
    return hits


_LAST_GEN_TS = 0.0
_QA_MIN_INTERVAL = 6.0


def _gemini_generate(prompt: str, model: str, max_tokens: int = 128, attempts: int = 8) -> str:
    """Gemini API（API キー認証）で 1 回生成する（429 は指数バックオフで再試行）。"""
    global _LAST_GEN_TS
    from systemone_pathfinder.config import load_dotenv

    wait = _QA_MIN_INTERVAL - (time.monotonic() - _LAST_GEN_TS)
    if wait > 0 and _LAST_GEN_TS:
        time.sleep(wait)
    load_dotenv(Path.cwd() / ".env")
    key = os.getenv("GEMINI_API_KEY", "").strip()
    if not key:
        raise RuntimeError("GEMINI_API_KEY is required for --qa")
    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        f"?key={key}"
    )
    payload = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.0, "maxOutputTokens": max_tokens},
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for attempt in range(attempts):
        try:
            with opener.open(req, timeout=120) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            _LAST_GEN_TS = time.monotonic()
            return data["candidates"][0]["content"]["parts"][0]["text"].strip()
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")[:300]
            if exc.code != 429 or attempt == attempts - 1:
                raise RuntimeError(f"Gemini generate failed ({exc.code}): {body}") from exc
            wait = 2 ** (attempt + 1)
            print(f"Gemini generate HTTP 429 (attempt {attempt + 1}/{attempts}); retrying in {wait}s", flush=True)
            time.sleep(wait)
        time.sleep(1.0)
    raise RuntimeError("unreachable")


def qa_question(
    question: str,
    kept_texts: List[str],
    gold_answers: Sequence[str],
    model: str,
    backend: str = "api",
) -> Dict[str, Any]:
    """残った記憶だけを文脈に回答を生成し、正解文字列の包含で採点する。

    backend="vertex" は LongMemEval ハーネスの Vertex 生成（ADC 認証）を再利用する。
    """
    context = "\n".join(kept_texts)[:100000]
    prompt = (
        "Answer the question using ONLY the facts below. Give the entity name only.\n\n"
        f"Facts:\n{context}\n\nQuestion: {question}\nAnswer:"
    )
    if backend == "vertex":
        from longmemeval_harness import _vertex_generate

        answer = _vertex_generate(prompt, model=model, max_tokens=64)
    else:
        answer = _gemini_generate(prompt, model=model, max_tokens=64)
    norm = _normalize(answer)
    golds = [_normalize(g) for g in gold_answers if g]
    correct = any(g and g in norm for g in golds)
    return {"qa_answer": answer[:200], "qa_correct": correct}


def evaluate_row(
    client: DecisionClient,
    row: Dict[str, Any],
    *,
    provider: str,
    limit_facts: int = 0,
    batch_size: int = 5,
    keep_threshold: float = 0.55,
    cluster_sim_threshold: float = 0.3,
    topic_sim_threshold: float = 0.3,
    revision_min_sim: float = 0.5,
    max_api_calls: int = 100000,
    symmetric: bool = False,
    qa: bool = False,
    qa_model: str = "gemini-3.5-flash-lite",
    qa_limit: int = 0,
    qa_backend: str = "api",
    reuse_kept: Optional[set] = None,
    temporal_mode: str = "prompt",
    temporal_prior_weight: float = 1.0,
) -> Dict[str, Any]:
    """1 条件をキュレーションし、記憶側指標（と任意で QA）を返す。"""
    entries = row_to_entries(row, limit_facts=limit_facts)
    t0 = time.perf_counter()
    if reuse_kept is not None:
        # 同じ文脈の別質問セット（sh/mh）でキュレーション結果を再利用する
        kept = set(reuse_kept)
        stats = {"stage2_api_calls": 0, "stage3_local_api_calls": 0,
                 "stage3_escalated_api_calls": 0, "cluster_count": 0}
    elif provider == "none":
        # 追記型記憶（キュレーションなし）の上限ベースライン
        kept = {e.id for e in entries}
        stats = {"stage2_api_calls": 0, "stage3_local_api_calls": 0,
                 "stage3_escalated_api_calls": 0, "cluster_count": 0}
    else:
        res = curate_memory(
            client,
            entries,
            policy=FACT_POLICY,
            keep_threshold=keep_threshold,
            cluster_sim_threshold=cluster_sim_threshold,
            topic_sim_threshold=topic_sim_threshold,
            revision_min_sim=revision_min_sim,
            batch_size=batch_size,
            max_api_calls=max_api_calls,
            symmetric_eval=symmetric,
            stage3_temporal_mode=temporal_mode,
            temporal_prior_weight=temporal_prior_weight,
        )
        kept = {d.entry_id for d in res.manifest.decisions if d.action == "keep"}
        stats = res.stats
    wall_s = time.perf_counter() - t0
    by_id = {e.id: e for e in entries}

    per_question: List[Dict[str, Any]] = []
    questions = row["questions"]
    answers = row["answers"]
    for qi, (q, gold) in enumerate(zip(questions, answers)):
        if qa_limit and qi >= qa_limit:
            break
        golds = gold if isinstance(gold, list) else [gold]
        evidence = find_evidence_ids(entries, golds)
        latest = evidence[-1] if evidence else None
        stale = evidence[:-1]
        rec: Dict[str, Any] = {
            "question": q,
            "gold": golds,
            "evidence": len(evidence),
            "latest_evidence": latest,
            "latest_kept": bool(latest and latest in kept),
            "any_evidence_kept": any(e in kept for e in evidence),
            "stale_kept": sum(1 for e in stale if e in kept),
            "stale_total": len(stale),
        }
        if qa:
            kept_texts = [by_id[eid].text for eid in sorted(kept, key=lambda x: int(x.split("_")[1]))]
            rec.update(qa_question(q, kept_texts, golds, qa_model, backend=qa_backend))
        per_question.append(rec)

    n = max(1, len(per_question))
    summary: Dict[str, Any] = {
        "source": row["metadata"]["source"],
        "provider": provider,
        "context_sha": hashlib.sha256(row["context"].encode("utf-8")).hexdigest()[:16],
        "reused_curation": reuse_kept is not None,
        "facts": len(entries),
        "kept": len(kept),
        "reduction_ratio": round(1.0 - len(kept) / max(1, len(entries)), 4),
        "questions": len(per_question),
        "latest_evidence_kept_rate": round(sum(1 for r in per_question if r["latest_kept"]) / n, 4),
        "any_evidence_kept_rate": round(sum(1 for r in per_question if r["any_evidence_kept"]) / n, 4),
        "stale_kept_rate": round(
            sum(r["stale_kept"] for r in per_question) / max(1, sum(r["stale_total"] for r in per_question)), 4
        ),
        "api_calls": stats["stage2_api_calls"] + stats["stage3_local_api_calls"] + stats["stage3_escalated_api_calls"],
        "stage2_api_calls": stats["stage2_api_calls"],
        "stage3_api_calls": stats["stage3_local_api_calls"] + stats["stage3_escalated_api_calls"],
        "clusters": stats["cluster_count"],
        "wall_s": round(wall_s, 2),
        "kept_ids": sorted(kept),
    }
    if qa:
        summary["qa_accuracy"] = round(sum(1 for r in per_question if r.get("qa_correct")) / n, 4)
    return {"summary": summary, "questions": per_question}


def build_client(provider: str) -> DecisionClient:
    """プロバイダ名からクライアントを作る。"""
    if provider in ("mock", "none"):
        return MockDecisionClient()
    if provider == "rule":
        from memory_baselines import RuleDecisionClient

        return RuleDecisionClient()
    from systemone_pathfinder.config import load_config
    from systemone_pathfinder.providers import create_client

    return create_client(load_config(Path.cwd()))


def main(argv: List[str] | None = None) -> int:
    """CLI エントリーポイント。"""
    parser = argparse.ArgumentParser(description="MemoryAgentBench memory-side evaluation")
    parser.add_argument("--provider", choices=["mock", "none", "rule", "systemone", "gemini"], default="rule")
    parser.add_argument("--sources", nargs="*", default=None, help="例: factconsolidation_sh_6k factconsolidation_mh_6k")
    parser.add_argument("--limit-rows", type=int, default=0)
    parser.add_argument("--limit-facts", type=int, default=0, help="各行の先頭 N 事実だけを使う（動作確認用）")
    parser.add_argument("--batch-size", type=int, default=5)
    parser.add_argument("--keep-threshold", type=float, default=0.55)
    parser.add_argument("--cluster-sim-threshold", type=float, default=0.3)
    parser.add_argument("--topic-sim-threshold", type=float, default=0.3)
    parser.add_argument("--revision-min-sim", type=float, default=0.5)
    parser.add_argument("--max-api-calls", type=int, default=100000)
    parser.add_argument("--symmetric", action="store_true", help="Stage 3 の両方向評価")
    parser.add_argument("--temporal-mode", choices=list(TEMPORAL_MODES), default="prompt", help="Stage 3 の時間メタデータ連携方式")
    parser.add_argument("--temporal-prior-weight", type=float, default=1.0, help="prompt_prior 時の時間事前ログオッズ重み")
    parser.add_argument("--qa", action="store_true", help="残った記憶から回答を生成し正解文字列で採点する（要 GEMINI_API_KEY）")
    parser.add_argument("--qa-model", type=str, default="gemini-3.5-flash-lite")
    parser.add_argument("--qa-backend", choices=["api", "vertex"], default="api", help="QA 生成の経路（vertex は VERTEX_PROJECT_ID が必要）")
    parser.add_argument("--qa-limit", type=int, default=0, help="各条件で QA する質問数の上限")
    parser.add_argument("--reuse", type=Path, default=None, help="同一文脈の先行結果 JSON からキュレーション結果を再利用する")
    parser.add_argument("--out", type=Path, default=RESULTS_PATH)
    args = parser.parse_args(argv)

    if not DATA_PATH.exists():
        raise SystemExit(f"dataset not found: {DATA_PATH}")

    reuse_sha: Optional[str] = None
    reuse_kept: Optional[set] = None
    if args.reuse:
        if args.limit_facts:
            raise SystemExit("--reuse cannot be combined with --limit-facts")
        prev = json.loads(args.reuse.read_text(encoding="utf-8"))
        first = prev["rows"][0]["summary"]
        reuse_sha = first.get("context_sha")
        reuse_kept = set(first.get("kept_ids") or [])
        if not reuse_sha or reuse_kept is None:
            raise SystemExit(f"no context_sha/kept_ids in {args.reuse}")

    client = build_client(args.provider)
    rows = load_rows(sources=args.sources, limit=args.limit_rows)
    results = []
    for row in rows:
        sha = hashlib.sha256(row["context"].encode("utf-8")).hexdigest()[:16]
        out = evaluate_row(
            client,
            row,
            provider=args.provider,
            reuse_kept=reuse_kept if sha == reuse_sha else None,
            limit_facts=args.limit_facts,
            batch_size=args.batch_size,
            keep_threshold=args.keep_threshold,
            cluster_sim_threshold=args.cluster_sim_threshold,
            topic_sim_threshold=args.topic_sim_threshold,
            revision_min_sim=args.revision_min_sim,
            max_api_calls=args.max_api_calls,
            symmetric=args.symmetric,
            qa=args.qa,
            qa_model=args.qa_model,
            qa_limit=args.qa_limit,
            qa_backend=args.qa_backend,
            temporal_mode=args.temporal_mode,
            temporal_prior_weight=args.temporal_prior_weight,
        )
        printable = {k: v for k, v in out["summary"].items() if k != "kept_ids"}
        print(json.dumps(printable, ensure_ascii=False), flush=True)
        results.append(out)

    payload = {
        "provider": args.provider,
        "settings": {
            "keep_threshold": args.keep_threshold,
            "cluster_sim_threshold": args.cluster_sim_threshold,
            "topic_sim_threshold": args.topic_sim_threshold,
            "revision_min_sim": args.revision_min_sim,
            "batch_size": args.batch_size,
            "symmetric": args.symmetric,
            "temporal_mode": args.temporal_mode,
            "temporal_prior_weight": args.temporal_prior_weight if args.temporal_mode == "prompt_prior" else 0.0,
            "limit_facts": args.limit_facts,
        },
        "rows": results,
    }
    args.out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nwrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
