"""完全再検証スイート（Exp 1〜Exp 5 + 統計集計 summarize）。

実行例:
  py experiments/revalidation_suite.py --exp exp1
  py experiments/revalidation_suite.py --exp exp5
  py experiments/revalidation_suite.py --exp exp4
  py experiments/revalidation_suite.py --exp exp2 --models baselines,gemini_s1_native
  py experiments/revalidation_suite.py --exp exp2 --models gemini_llm_native,gemini_s1_condA,gemini_llm_condA
  py experiments/revalidation_suite.py --exp exp2 --models local_s1_condA
  py experiments/revalidation_suite.py --exp exp3
  py experiments/revalidation_suite.py --exp summarize
"""

from __future__ import annotations

import argparse
import json
import math
import os
import random
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from collections import Counter
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))
sys.path.insert(0, str(PROJECT_ROOT / "experiments"))

from llm_baseline_client import GeminiGenerativeBaselineClient
from stdlib_queries_100 import (
    LEXICAL_CASES,
    NEGATIVE_CASES,
    SEMANTIC_CASES,
    STDLIB_SKIP_DIRS,
    get_stdlib_root,
    validate_dataset,
)

from systemone_pathfinder.baselines import tokenize_text
from systemone_pathfinder.binary_bayes import ProbabilisticBinarySearch
from systemone_pathfinder.calibration import compute_brier_score, compute_ece
from systemone_pathfinder.client import DecisionClient, SystemOneHttpClient, SystemOneResponse
from systemone_pathfinder.config import load_dotenv
from systemone_pathfinder.providers import GeminiDecisionClient
from systemone_pathfinder.sprt import SPRTMonitor
from systemone_pathfinder.stats import (
    bootstrap_ci,
    clopper_pearson_ci,
    mcnemar_exact_test,
    wilcoxon_signed_rank_test,
)
from systemone_pathfinder.tree_search import AstSummaryTreeAdapter, FileSystemTreeAdapter, Pathfinder, TreeNode

LOGS_DIR = Path(__file__).resolve().parent / "revalidation_logs"
SUMMARY_PATH = Path(__file__).resolve().parent / "revalidation_summary.json"


class TokenTrackingClient:
    """DecisionClient をラップし、呼び出しごとのトークン数とパース失敗数を集計する。"""

    def __init__(self, inner: DecisionClient) -> None:
        self._inner = inner
        self.total_input_tokens = 0
        self.total_output_tokens = 0
        self.api_calls = 0

    def reset_counters(self) -> None:
        self.total_input_tokens = 0
        self.total_output_tokens = 0
        self.api_calls = 0

    def decide(self, state: str, questions: Dict[str, Dict[str, Any]]) -> SystemOneResponse:
        resp = self._inner.decide(state=state, questions=questions)
        self.total_input_tokens += getattr(resp, "input_tokens", 0)
        self.total_output_tokens += getattr(resp, "output_tokens", 0)
        self.api_calls += 1
        return resp


def load_completed_keys(log_path: Path) -> Set[str]:
    """既存の JSONL ログから完了済み run_key 集合を読み込む。"""
    completed: Set[str] = set()
    if not log_path.is_file():
        return completed
    with log_path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                rk = obj.get("run_key")
                if isinstance(rk, str):
                    completed.add(rk)
            except json.JSONDecodeError:
                continue
    return completed


def load_jsonl_records(log_path: Path) -> List[Dict[str, Any]]:
    """JSONL から重複排除済みレコード一覧（後勝ち）を読み込む。"""
    if not log_path.is_file():
        return []
    by_key: Dict[str, Dict[str, Any]] = {}
    with log_path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                rk = obj.get("run_key")
                if isinstance(rk, str):
                    by_key[rk] = obj
            except json.JSONDecodeError:
                continue
    return list(by_key.values())


def append_jsonl(log_path: Path, record: Dict[str, Any]) -> None:
    """1 レコードを即時 flush 付きで JSONL へ追記する。"""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        fh.flush()


def get_api_key() -> str:
    load_dotenv(PROJECT_ROOT / ".env")
    key = os.getenv("DECIDER_API_KEY", "").strip() or os.getenv("GEMINI_API_KEY", "").strip()
    if not key:
        raise RuntimeError("GEMINI_API_KEY or DECIDER_API_KEY is not set.")
    return key


def get_local_systemone_client() -> Optional[SystemOneHttpClient]:
    """M1 ローカル System One サーバーが疎通可能ならクライアントを返す。"""
    load_dotenv(PROJECT_ROOT / ".env")
    endpoint = os.getenv("LOCAL_SYSTEMONE_ENDPOINT") or os.getenv("DECIDER_ENDPOINT", "http://127.0.0.1:8001")
    if "generativelanguage.googleapis.com" in endpoint:
        endpoint = "http://127.0.0.1:8001"
    model = os.getenv("LOCAL_SYSTEMONE_MODEL", "strands-decider-e2b")
    client = SystemOneHttpClient(endpoint=endpoint, model=model, timeout_sec=15.0, bypass_proxy=True)
    if client.health_check():
        return client
    return None


def collect_stdlib_corpus(stdlib_root: Path) -> List[Path]:
    return sorted(
        p for p in stdlib_root.rglob("*.py")
        if not (set(p.relative_to(stdlib_root).parts) & STDLIB_SKIP_DIRS)
    )


def _extract_noul_prob(ans: Dict[str, Any], default: float = 0.5) -> float:
    for key in ("noul", "probability", "confidence"):
        if key in ans and ans[key] is not None:
            return float(ans[key])
    return default


# ==============================================================================
# Exp 1: 評価器単体の較正・速度・トークン比較
# ==============================================================================
def run_exp1() -> None:
    log_path = LOGS_DIR / "exp1_calibration.jsonl"
    completed = load_completed_keys(log_path)
    stdlib_root = get_stdlib_root()
    validate_dataset(stdlib_root)
    corpus = collect_stdlib_corpus(stdlib_root)
    adapter = AstSummaryTreeAdapter(stdlib_root, skip_dirs=STDLIB_SKIP_DIRS, allowed_extensions={".py"})

    rng = random.Random(2026)
    all_pos = list(LEXICAL_CASES) + list(SEMANTIC_CASES)
    rng.shuffle(all_pos)

    # 1) 葉十分性 100 件 (正例 50 + 負例 50)
    leaf_items: List[Tuple[str, str, str, int]] = []  # (qid, query, rel_path, label)
    for idx, (qid, query, rel) in enumerate(all_pos[:50]):
        leaf_items.append((f"leaf_pos_{idx:02d}", query, rel, 1))

    all_rels = [p.relative_to(stdlib_root).as_posix() for p in corpus]
    for idx in range(50):
        if idx < len(NEGATIVE_CASES):
            _, query = NEGATIVE_CASES[idx]
            rel = rng.choice(all_rels)
        else:
            _, query, true_rel = all_pos[50 + (idx - len(NEGATIVE_CASES))]
            rel = rng.choice([r for r in all_rels if r != true_rel])
        leaf_items.append((f"leaf_neg_{idx:02d}", query, rel, 0))

    # 2) 分岐選択 100 件 (サイズ 6-10 の子集合に正解 1 + 無関係 5-9)
    branch_items: List[Tuple[str, str, str, List[str]]] = []
    pos_pool = (all_pos * 2)[:100]
    for idx, (_, query, true_rel) in enumerate(pos_pool):
        k = rng.randint(6, 10)
        distractors = rng.sample([r for r in all_rels if r != true_rel], k - 1)
        cands = [true_rel] + distractors
        rng.shuffle(cands)
        branch_items.append((f"branch_{idx:03d}", query, true_rel, cands))

    api_key = get_api_key()
    models: List[Tuple[str, DecisionClient]] = [
        ("gemini-decision-1", GeminiDecisionClient(api_key=api_key, model="gemini-decision-1", timeout_sec=60.0)),
        ("gemini-3.5-flash-lite", GeminiGenerativeBaselineClient(api_key=api_key, model="gemini-3.5-flash-lite", timeout_sec=60.0)),
    ]
    local_cli = get_local_systemone_client()
    if local_cli is not None:
        models.append(("strands-decider-e2b", local_cli))
    else:
        print("[Exp 1] Local M1 strands-decider-e2b unreachable; skipping local model.", flush=True)

    for model_name, client in models:
        print(f"=== [Exp 1] Model: {model_name} ===", flush=True)
        for qid, query, rel, label in leaf_items:
            rk = f"exp1:{model_name}:leaf:ast:{qid}"
            if rk in completed:
                continue
            node = adapter.get_node(str(stdlib_root / rel))
            content = adapter.read_leaf_content(node.node_id)
            state = f"Query: {query}\nDocument: {node.label}\nContent:\n{content}"
            questions = {
                "is_sufficient": {
                    "type": "noul",
                    "instructions": "Does this document contain relevant evidence to answer the Query?",
                }
            }
            resp = client.decide(state=state, questions=questions)
            prob = _extract_noul_prob(resp.answers.get("is_sufficient", {}), default=0.5)
            parse_failed = bool(getattr(client, "last_parse_failed", False))
            rec = {
                "run_key": rk,
                "exp": "exp1",
                "task": "leaf",
                "model": model_name,
                "query_id": qid,
                "prob": prob,
                "label": label,
                "latency_ms": round(resp.latency_ms, 2),
                "input_tokens": resp.input_tokens,
                "output_tokens": resp.output_tokens,
                "parse_failed": parse_failed,
            }
            append_jsonl(log_path, rec)
            completed.add(rk)

        for qid, query, true_rel, cands in branch_items:
            rk = f"exp1:{model_name}:branch:ast:{qid}"
            if rk in completed:
                continue
            criteria: Dict[str, str] = {}
            true_key = ""
            for i, rel in enumerate(cands):
                ck = f"c_{i}"
                node = adapter.get_node(str(stdlib_root / rel))
                criteria[ck] = node.summary
                if rel == true_rel:
                    true_key = ck
            state = f"Query: {query}\nCurrent Node: stdlib_root"
            questions = {
                "next_branch": {
                    "type": "choice",
                    "instructions": "Select the branch most likely to contain the answer to the Query.",
                    "criteria": criteria,
                }
            }
            resp = client.decide(state=state, questions=questions)
            ans = resp.answers.get("next_branch", {})
            probs = ans.get("probabilities", {})
            best_key = max(probs, key=lambda k: float(probs[k])) if probs else ""
            top_prob = float(probs.get(best_key, 0.5)) if best_key else 0.5
            true_prob = float(probs.get(true_key, 0.0))
            is_correct = 1 if best_key == true_key else 0
            parse_failed = bool(getattr(client, "last_parse_failed", False))
            rec = {
                "run_key": rk,
                "exp": "exp1",
                "task": "branch",
                "model": model_name,
                "query_id": qid,
                "prob": top_prob,
                "true_prob": true_prob,
                "label": is_correct,
                "latency_ms": round(resp.latency_ms, 2),
                "input_tokens": resp.input_tokens,
                "output_tokens": resp.output_tokens,
                "parse_failed": parse_failed,
            }
            append_jsonl(log_path, rec)
            completed.add(rk)

        print(f"  [Exp 1] Completed {model_name}", flush=True)


# ==============================================================================
# Exp 2: 大規模公開木探索（Python 3.13 標準ライブラリ 505 ファイル）
# ==============================================================================
def run_exp2(model_groups: List[str]) -> None:
    log_path = LOGS_DIR / "exp2_tree.jsonl"
    completed = load_completed_keys(log_path)
    stdlib_root = get_stdlib_root()
    validate_dataset(stdlib_root)
    corpus = collect_stdlib_corpus(stdlib_root)
    print(f"[Exp 2] Corpus: {stdlib_root} ({len(corpus)} .py files)", flush=True)

    all_100 = (
        [(qid, q, rel, "lexical") for qid, q, rel in LEXICAL_CASES]
        + [(qid, q, rel, "semantic") for qid, q, rel in SEMANTIC_CASES]
        + [(qid, q, "", "negative") for qid, q in NEGATIVE_CASES]
    )
    strat_60 = (
        [(qid, q, rel, "lexical") for qid, q, rel in LEXICAL_CASES[:20]]
        + [(qid, q, rel, "semantic") for qid, q, rel in SEMANTIC_CASES[:20]]
        + [(qid, q, "", "negative") for qid, q in NEGATIVE_CASES[:20]]
    )

    if "baselines" in model_groups:
        _run_exp2_baselines(log_path, completed, stdlib_root, corpus)

    need_gemini = any(
        g in model_groups
        for g in ("gemini_s1_native", "gemini_s1_condA", "dense_rag")
    ) or (
        os.getenv("USE_VERTEX_LLM", "").strip() != "1"
        and any(g in model_groups for g in ("gemini_llm_condA", "gemini_llm_native", "gemini_llm_sparse"))
    )
    api_key = get_api_key() if need_gemini else ""

    if "dense_rag" in model_groups:
        _run_exp2_dense_rag(log_path, completed, stdlib_root, corpus, api_key)

    view_a = FileSystemTreeAdapter(stdlib_root, skip_dirs=STDLIB_SKIP_DIRS, allowed_extensions={".py"})
    view_b = AstSummaryTreeAdapter(stdlib_root, skip_dirs=STDLIB_SKIP_DIRS, allowed_extensions={".py"})

    if "gemini_s1_native" in model_groups:
        client = GeminiDecisionClient(api_key=api_key, model="gemini-decision-1", timeout_sec=30.0)
        for view_name, adapter in (("view_a", view_a), ("view_b", view_b)):
            _run_exp2_pathfinder(
                log_path=log_path,
                completed=completed,
                stdlib_root=stdlib_root,
                cases=all_100,
                model_key="gemini_s1_native",
                condition="condB_native255",
                view_name=view_name,
                client=client,
                adapter=adapter,
                choice_batch_size=255,
                noul_batch_size=10,
            )

    if "gemini_s1_condA" in model_groups:
        client = GeminiDecisionClient(api_key=api_key, model="gemini-decision-1", timeout_sec=30.0)
        _run_exp2_pathfinder(
            log_path=log_path,
            completed=completed,
            stdlib_root=stdlib_root,
            cases=strat_60,
            model_key="gemini_s1_condA",
            condition="condA_m12_n10",
            view_name="view_b",
            client=client,
            adapter=view_b,
            choice_batch_size=12,
            noul_batch_size=10,
        )

    if "gemini_llm_condA" in model_groups:
        client = GeminiGenerativeBaselineClient(api_key=api_key, model="gemini-3.5-flash-lite", timeout_sec=45.0)
        _run_exp2_pathfinder(
            log_path=log_path,
            completed=completed,
            stdlib_root=stdlib_root,
            cases=strat_60,
            model_key="gemini_llm_condA",
            condition="condA_m12_n10",
            view_name="view_b",
            client=client,
            adapter=view_b,
            choice_batch_size=12,
            noul_batch_size=10,
        )

    if "gemini_llm_native" in model_groups:
        client = GeminiGenerativeBaselineClient(api_key=api_key, model="gemini-3.5-flash-lite", timeout_sec=60.0)
        _run_exp2_pathfinder(
            log_path=log_path,
            completed=completed,
            stdlib_root=stdlib_root,
            cases=strat_60,
            model_key="gemini_llm_native",
            condition="condB_native255",
            view_name="view_b",
            client=client,
            adapter=view_b,
            choice_batch_size=255,
            noul_batch_size=10,
        )

    if "gemini_llm_sparse" in model_groups:
        client = GeminiGenerativeBaselineClient(
            api_key=api_key,
            model="gemini-3.5-flash-lite",
            timeout_sec=60.0,
            sparse_top_k=5,
        )
        _run_exp2_pathfinder(
            log_path=log_path,
            completed=completed,
            stdlib_root=stdlib_root,
            cases=strat_60,
            model_key="gemini_llm_sparse",
            condition="condC_sparse_top5",
            view_name="view_b",
            client=client,
            adapter=view_b,
            choice_batch_size=255,
            noul_batch_size=10,
        )

    if "local_s1_condA" in model_groups:
        local_cli = get_local_systemone_client()
        if local_cli is None:
            print("[Exp 2] Local M1 strands-decider-e2b unreachable; skipping local_s1_condA.", flush=True)
        else:
            _run_exp2_pathfinder(
                log_path=log_path,
                completed=completed,
                stdlib_root=stdlib_root,
                cases=strat_60,
                model_key="local_s1_condA",
                condition="condA_m12_n10",
                view_name="view_b",
                client=local_cli,
                adapter=view_b,
                choice_batch_size=12,
                noul_batch_size=10,
            )


def _run_exp2_baselines(
    log_path: Path,
    completed: Set[str],
    stdlib_root: Path,
    corpus: List[Path],
) -> None:
    pos_cases = (
        [(qid, q, rel, "lexical") for qid, q, rel in LEXICAL_CASES]
        + [(qid, q, rel, "semantic") for qid, q, rel in SEMANTIC_CASES]
    )
    need_any = any(
        f"exp2:{m}:nonai:full:{qid}" not in completed
        for m in ("brute_force_grep", "sqlite_fts5", "tfidf_vector_rag")
        for qid, _, _, _ in pos_cases
    )
    if not need_any:
        print("[Exp 2] Baselines already completed; skipping.", flush=True)
        return

    file_texts: Dict[str, str] = {}
    for f in corpus:
        rel = f.relative_to(stdlib_root).as_posix()
        file_texts[rel] = f.read_text(encoding="utf-8", errors="replace")[:20000]

    # SQLite FTS5
    t0 = time.perf_counter()
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE VIRTUAL TABLE docs USING fts5(rel_path, content)")
    fts_rows = [(rel, " ".join(tokenize_text(f"{rel} {txt}"))) for rel, txt in file_texts.items()]
    conn.executemany("INSERT INTO docs(rel_path, content) VALUES (?, ?)", fts_rows)
    conn.commit()
    fts_build_ms = (time.perf_counter() - t0) * 1000.0

    # TF-IDF RAG (1000-char chunks)
    t0 = time.perf_counter()
    chunks: List[Tuple[str, Counter[str]]] = []
    df: Counter[str] = Counter()
    for rel, txt in file_texts.items():
        for i in range(0, max(1, len(txt)), 1000):
            seg = txt[i : i + 1000]
            toks = tokenize_text(f"{rel} {seg}")
            if not toks:
                continue
            tf = Counter(toks)
            chunks.append((rel, tf))
            df.update(tf.keys())
    n_chunks = max(1, len(chunks))
    idf = {t: math.log((n_chunks + 1) / (cnt + 1)) + 1.0 for t, cnt in df.items()}
    chunk_norms = [
        math.sqrt(sum((cnt * idf.get(t, 1.0)) ** 2 for t, cnt in tf.items())) or 1.0
        for _, tf in chunks
    ]
    tfidf_build_ms = (time.perf_counter() - t0) * 1000.0

    def run_grep(q: str, top_k: int = 3) -> Tuple[List[str], float]:
        ts = time.perf_counter()
        q_toks = set(tokenize_text(q))
        scored: List[Tuple[str, int]] = []
        for rel, txt in file_texts.items():
            low = txt.lower()
            h = sum(1 for t in q_toks if t in low)
            if h > 0:
                scored.append((rel, h))
        scored.sort(key=lambda x: x[1], reverse=True)
        return [r for r, _ in scored[:top_k]], (time.perf_counter() - ts) * 1000.0

    def run_fts(q: str, top_k: int = 3) -> Tuple[List[str], float]:
        ts = time.perf_counter()
        toks = [t.replace('"', "") for t in tokenize_text(q) if t.strip()]
        if not toks:
            return [], 0.0
        fts_q = " OR ".join(f'"{t}"' for t in toks[:12])
        cur = conn.execute(
            "SELECT rel_path, -bm25(docs) AS score FROM docs WHERE docs MATCH ? ORDER BY score DESC LIMIT ?",
            (fts_q, top_k),
        )
        return [r[0] for r in cur.fetchall()], (time.perf_counter() - ts) * 1000.0

    def run_tfidf(q: str, top_k: int = 3) -> Tuple[List[str], float]:
        ts = time.perf_counter()
        q_tf = Counter(tokenize_text(q))
        q_vec = {t: cnt * idf.get(t, 1.0) for t, cnt in q_tf.items()}
        q_norm = math.sqrt(sum(v * v for v in q_vec.values())) or 1.0
        best: Dict[str, float] = {}
        for idx, (rel, tf) in enumerate(chunks):
            dot = sum(qv * (tf[t] * idf.get(t, 1.0)) for t, qv in q_vec.items() if t in tf)
            if dot > 0:
                sim = dot / (q_norm * chunk_norms[idx])
                if sim > best.get(rel, 0.0):
                    best[rel] = sim
        hits = [r for r, _ in sorted(best.items(), key=lambda x: x[1], reverse=True)[:top_k]]
        return hits, (time.perf_counter() - ts) * 1000.0

    for qid, query, expected_rel, stratum in pos_cases:
        for m_name, fn, b_ms in (
            ("brute_force_grep", run_grep, 0.0),
            ("sqlite_fts5", run_fts, fts_build_ms),
            ("tfidf_vector_rag", run_tfidf, tfidf_build_ms),
        ):
            rk = f"exp2:{m_name}:nonai:full:{qid}"
            if rk in completed:
                continue
            hits, s_ms = fn(query, top_k=3)
            rec = {
                "run_key": rk,
                "exp": "exp2",
                "model": m_name,
                "condition": "nonai",
                "view": "full",
                "query_id": qid,
                "stratum": stratum,
                "expected": expected_rel,
                "top1": hits[0] if hits else "NONE",
                "r1": bool(hits and hits[0] == expected_rel),
                "r3": expected_rel in hits,
                "build_ms": round(b_ms, 2),
                "latency_ms": round(s_ms, 3),
                "expansions": 0,
                "leaf_checks": 0,
                "api_calls": 0,
                "input_tokens": 0,
                "output_tokens": 0,
                "parse_failures": 0,
                "stopped_by_sprt": False,
            }
            append_jsonl(log_path, rec)
            completed.add(rk)
    print(f"[Exp 2] Baselines done (FTS5 build={fts_build_ms:.1f}ms, TF-IDF build={tfidf_build_ms:.1f}ms)", flush=True)


def _embed_api_request(
    url: str,
    payload: Dict[str, Any],
    api_key: str,
    bearer_token: str = "",
) -> Tuple[Dict[str, Any], float]:
    """Gemini / Vertex Embedding API 呼び出し（429/503 リトライ付き、sleep は遅延計測から除外）。"""
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    for attempt in range(7):
        headers = {"Content-Type": "application/json"}
        if bearer_token:
            headers["Authorization"] = f"Bearer {bearer_token}"
        else:
            headers["x-goog-api-key"] = api_key
        req = urllib.request.Request(url, data=raw, headers=headers, method="POST")
        t0 = time.perf_counter()
        try:
            with urllib.request.urlopen(req, timeout=60.0) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            return data, (time.perf_counter() - t0) * 1000.0
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")
            if exc.code in (429, 503) and attempt < 6:
                m = re.search(r"retry\s+in\s+(\d+(?:\.\d+)?)s", err_body, re.IGNORECASE)
                delay = min(70.0, float(m.group(1)) + 1.5) if m else min(64.0, float(2 ** (attempt + 1)))
                print(f"  [Embed] HTTP {exc.code} (attempt {attempt + 1}/7); retrying in {delay:.1f}s", flush=True)
                time.sleep(delay)
                continue
            raise RuntimeError(f"Gemini Embedding HTTP {exc.code}: {err_body}") from exc
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            if attempt < 6:
                delay = min(32.0, float(2 ** (attempt + 1)))
                time.sleep(delay)
                continue
            raise RuntimeError(f"Gemini Embedding failed: {exc}") from exc
    raise RuntimeError("Gemini Embedding retries exhausted")


def _l2_normalize(vec: Sequence[float]) -> List[float]:
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


def _run_exp2_dense_rag(
    log_path: Path,
    completed: Set[str],
    stdlib_root: Path,
    corpus: List[Path],
    api_key: str,
) -> None:
    """gemini-embedding-001 による Dense Embedding RAG および Hybrid (Dense + FTS5 RRF) を評価する。"""
    import subprocess

    pos_cases = (
        [(qid, q, rel, "lexical") for qid, q, rel in LEXICAL_CASES]
        + [(qid, q, rel, "semantic") for qid, q, rel in SEMANTIC_CASES]
    )
    need_any = any(
        f"exp2:{m}:dense_emb:full:{qid}" not in completed
        for m in ("dense_embedding_rag", "hybrid_dense_fts5_rrf")
        for qid, _, _, _ in pos_cases
    )
    if not need_any:
        print("[Exp 2] Dense/Hybrid RAG already completed; skipping.", flush=True)
        return

    embed_model = "gemini-embedding-001"
    use_vertex = os.getenv("USE_VERTEX_LLM", "").strip() == "1"
    vertex_proj = os.getenv("VERTEX_PROJECT_ID", "").strip()
    bearer_token = ""
    if use_vertex and vertex_proj:
        bearer_token = subprocess.check_output(
            ["gcloud", "auth", "application-default", "print-access-token"],
            shell=True,
            text=True,
        ).strip()
        predict_url = (
            f"https://aiplatform.googleapis.com/v1/projects/{vertex_proj}"
            f"/locations/global/publishers/google/models/{embed_model}:predict"
        )
    else:
        predict_url = ""
        batch_url = f"https://generativelanguage.googleapis.com/v1beta/models/{embed_model}:batchEmbedContents"
        single_url = f"https://generativelanguage.googleapis.com/v1beta/models/{embed_model}:embedContent"

    # 1) FTS5 構築（Hybrid RRF 用）
    t_fts0 = time.perf_counter()
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE VIRTUAL TABLE docs USING fts5(rel_path, content)")
    doc_items: List[Tuple[str, str]] = []
    fts_rows: List[Tuple[str, str]] = []
    for f in corpus:
        rel = f.relative_to(stdlib_root).as_posix()
        txt = f.read_text(encoding="utf-8", errors="replace")[:20000]
        doc_items.append((rel, f"File: {rel}\n{txt[:1500]}"))
        fts_rows.append((rel, " ".join(tokenize_text(f"{rel} {txt}"))))
    conn.executemany("INSERT INTO docs(rel_path, content) VALUES (?, ?)", fts_rows)
    conn.commit()
    fts_build_ms = (time.perf_counter() - t_fts0) * 1000.0

    # 2) 全 505 ファイルの Dense Embedding 構築（20 件バッチ × 26 回）
    print(f"[Exp 2] Building Dense Embedding index ({len(doc_items)} files via {embed_model}, vertex={bool(bearer_token)})...", flush=True)
    doc_vecs: List[Tuple[str, List[float]]] = []
    embed_build_ms = 0.0
    for start in range(0, len(doc_items), 20):
        batch = doc_items[start : start + 20]
        if bearer_token:
            payload = {
                "instances": [
                    {"content": text, "task_type": "RETRIEVAL_DOCUMENT"}
                    for _, text in batch
                ]
            }
            data, lat_ms = _embed_api_request(predict_url, payload, api_key="", bearer_token=bearer_token)
            preds = data.get("predictions", [])
            if len(preds) != len(batch):
                raise RuntimeError(f"Unexpected Vertex embedding count: {len(preds)} != {len(batch)}")
            for (rel, _), pred in zip(batch, preds):
                doc_vecs.append((rel, _l2_normalize(pred["embeddings"]["values"])))
        else:
            payload = {
                "requests": [
                    {
                        "model": f"models/{embed_model}",
                        "content": {"parts": [{"text": text}]},
                        "taskType": "RETRIEVAL_DOCUMENT",
                    }
                    for _, text in batch
                ]
            }
            data, lat_ms = _embed_api_request(batch_url, payload, api_key=api_key)
            embs = data.get("embeddings", [])
            if len(embs) != len(batch):
                raise RuntimeError(f"Unexpected embedding count: {len(embs)} != {len(batch)}")
            for (rel, _), emb in zip(batch, embs):
                doc_vecs.append((rel, _l2_normalize(emb["values"])))
        embed_build_ms += lat_ms
    hybrid_build_ms = embed_build_ms + fts_build_ms
    print(
        f"[Exp 2] Dense index built in {embed_build_ms:.1f}ms (Hybrid build={hybrid_build_ms:.1f}ms)",
        flush=True,
    )

    # 3) 70 正例の評価
    for idx, (qid, query, expected_rel, stratum) in enumerate(pos_cases, 1):
        rk_dense = f"exp2:dense_embedding_rag:dense_emb:full:{qid}"
        rk_hybrid = f"exp2:hybrid_dense_fts5_rrf:dense_emb:full:{qid}"
        if rk_dense in completed and rk_hybrid in completed:
            continue

        if bearer_token:
            q_payload = {"instances": [{"content": query, "task_type": "RETRIEVAL_QUERY"}]}
            q_data, q_embed_ms = _embed_api_request(predict_url, q_payload, api_key="", bearer_token=bearer_token)
            q_raw_vec = q_data["predictions"][0]["embeddings"]["values"]
        else:
            q_payload = {
                "model": f"models/{embed_model}",
                "content": {"parts": [{"text": query}]},
                "taskType": "RETRIEVAL_QUERY",
            }
            q_data, q_embed_ms = _embed_api_request(single_url, q_payload, api_key=api_key)
            q_raw_vec = q_data["embedding"]["values"]
        t_sim0 = time.perf_counter()
        q_vec = _l2_normalize(q_raw_vec)
        scored = [
            (rel, sum(a * b for a, b in zip(q_vec, dvec)))
            for rel, dvec in doc_vecs
        ]
        scored.sort(key=lambda x: x[1], reverse=True)
        sim_ms = (time.perf_counter() - t_sim0) * 1000.0
        dense_hits = [r for r, _ in scored[:3]]
        dense_search_ms = q_embed_ms + sim_ms

        # FTS5 上位 20 件と Dense 上位 20 件で RRF (k=60)
        t_rrf0 = time.perf_counter()
        toks = [t.replace('"', "") for t in tokenize_text(query) if t.strip()]
        fts_ranked: List[str] = []
        if toks:
            fts_q = " OR ".join(f'"{t}"' for t in toks[:12])
            cur = conn.execute(
                "SELECT rel_path, -bm25(docs) AS score FROM docs WHERE docs MATCH ? ORDER BY score DESC LIMIT 20",
                (fts_q,),
            )
            fts_ranked = [r[0] for r in cur.fetchall()]
        rrf_scores: Dict[str, float] = {}
        for rank, (rel, _) in enumerate(scored[:20], 1):
            rrf_scores[rel] = rrf_scores.get(rel, 0.0) + 1.0 / (60.0 + rank)
        for rank, rel in enumerate(fts_ranked, 1):
            rrf_scores[rel] = rrf_scores.get(rel, 0.0) + 1.0 / (60.0 + rank)
        hybrid_hits = [r for r, _ in sorted(rrf_scores.items(), key=lambda x: x[1], reverse=True)[:3]]
        rrf_ms = (time.perf_counter() - t_rrf0) * 1000.0
        hybrid_search_ms = dense_search_ms + rrf_ms

        if rk_dense not in completed:
            append_jsonl(
                log_path,
                {
                    "run_key": rk_dense,
                    "exp": "exp2",
                    "model": "dense_embedding_rag",
                    "condition": "dense_emb",
                    "view": "full",
                    "query_id": qid,
                    "stratum": stratum,
                    "expected": expected_rel,
                    "top1": dense_hits[0] if dense_hits else "NONE",
                    "r1": bool(dense_hits and dense_hits[0] == expected_rel),
                    "r3": expected_rel in dense_hits,
                    "build_ms": round(embed_build_ms, 2),
                    "latency_ms": round(dense_search_ms, 2),
                    "expansions": 0,
                    "leaf_checks": 0,
                    "api_calls": 1,
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "parse_failures": 0,
                    "stopped_by_sprt": False,
                },
            )
            completed.add(rk_dense)

        if rk_hybrid not in completed:
            append_jsonl(
                log_path,
                {
                    "run_key": rk_hybrid,
                    "exp": "exp2",
                    "model": "hybrid_dense_fts5_rrf",
                    "condition": "dense_emb",
                    "view": "full",
                    "query_id": qid,
                    "stratum": stratum,
                    "expected": expected_rel,
                    "top1": hybrid_hits[0] if hybrid_hits else "NONE",
                    "r1": bool(hybrid_hits and hybrid_hits[0] == expected_rel),
                    "r3": expected_rel in hybrid_hits,
                    "build_ms": round(hybrid_build_ms, 2),
                    "latency_ms": round(hybrid_search_ms, 2),
                    "expansions": 0,
                    "leaf_checks": 0,
                    "api_calls": 1,
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "parse_failures": 0,
                    "stopped_by_sprt": False,
                },
            )
            completed.add(rk_hybrid)

        if idx % 10 == 0 or idx == len(pos_cases):
            print(f"  [Dense/Hybrid {idx:2d}/{len(pos_cases)}] dense_r1={dense_hits[0] == expected_rel} hybrid_r1={hybrid_hits[0] == expected_rel}", flush=True)


def _run_exp2_pathfinder(
    log_path: Path,
    completed: Set[str],
    stdlib_root: Path,
    cases: List[Tuple[str, str, str, str]],
    model_key: str,
    condition: str,
    view_name: str,
    client: DecisionClient,
    adapter: FileSystemTreeAdapter,
    choice_batch_size: int,
    noul_batch_size: int,
) -> None:
    print(f"=== [Exp 2] {model_key} ({condition}, {view_name}, n={len(cases)}) ===", flush=True)
    finder = Pathfinder(
        client=client,
        adapter=adapter,
        temperature=1.0,
        stop_threshold=0.70,
        max_expansions=8,
        max_depth=4,
        choice_batch_size=choice_batch_size,
        noul_batch_size=noul_batch_size,
        scoring_mode="normalized",
    )
    for idx, (qid, query, expected_rel, stratum) in enumerate(cases, 1):
        rk = f"exp2:{model_key}:{condition}:{view_name}:{qid}"
        if rk in completed:
            continue
        prev_pf = getattr(client, "parse_failures", 0)
        res = finder.search(query=query, root_id=str(stdlib_root), top_k=1)
        new_pf = getattr(client, "parse_failures", 0) - prev_pf
        hit_rel = (
            Path(res.targets[0].node.node_id).relative_to(stdlib_root).as_posix()
            if res.targets
            else "NONE"
        )
        r1 = (hit_rel == expected_rel) if expected_rel else False
        rec = {
            "run_key": rk,
            "exp": "exp2",
            "model": model_key,
            "condition": condition,
            "view": view_name,
            "query_id": qid,
            "stratum": stratum,
            "expected": expected_rel,
            "top1": hit_rel,
            "r1": r1,
            "r3": r1,
            "build_ms": 0.0,
            "latency_ms": round(res.total_latency_ms, 2),
            "expansions": res.expansions,
            "leaf_checks": res.leaf_checks,
            "api_calls": res.api_calls,
            "input_tokens": res.total_input_tokens,
            "output_tokens": res.total_output_tokens,
            "parse_failures": new_pf,
            "stopped_by_sprt": res.stopped_by_sprt,
        }
        append_jsonl(log_path, rec)
        completed.add(rk)
        print(
            f"  [{idx:3d}/{len(cases)}] {qid} ({stratum}) -> {hit_rel} "
            f"(r1={r1}, calls={res.api_calls}, ms={res.total_latency_ms:.0f}, in_tok={res.total_input_tokens}, out_tok={res.total_output_tokens})",
            flush=True,
        )


# ==============================================================================
# Exp 3: Beta SPRT 感度パレート検証
# ==============================================================================
def run_exp3() -> None:
    log_path = LOGS_DIR / "exp3_sprt.jsonl"
    completed = load_completed_keys(log_path)
    stdlib_root = get_stdlib_root()
    validate_dataset(stdlib_root)
    api_key = get_api_key()
    client = GeminiDecisionClient(api_key=api_key, model="gemini-decision-1", timeout_sec=30.0)
    view_b = AstSummaryTreeAdapter(stdlib_root, skip_dirs=STDLIB_SKIP_DIRS, allowed_extensions={".py"})

    all_100 = (
        [(qid, q, rel, "lexical") for qid, q, rel in LEXICAL_CASES]
        + [(qid, q, rel, "semantic") for qid, q, rel in SEMANTIC_CASES]
        + [(qid, q, "", "negative") for qid, q in NEGATIVE_CASES]
    )

    configs = [
        ("sprt_conservative", 0.35, 0.55),
        ("sprt_aggressive", 0.20, 0.75),
    ]
    for cond_name, th0, th1 in configs:
        print(f"=== [Exp 3] {cond_name} (theta0={th0}, theta1={th1}) ===", flush=True)
        sprt = SPRTMonitor(theta0=th0, theta1=th1, alpha=0.05, beta=0.10, mode="beta_density", concentration=4.0)
        finder = Pathfinder(
            client=client,
            adapter=view_b,
            temperature=1.0,
            stop_threshold=0.70,
            max_expansions=8,
            max_depth=4,
            choice_batch_size=255,
            scoring_mode="normalized",
            sprt_monitor=sprt,
        )
        for idx, (qid, query, expected_rel, stratum) in enumerate(all_100, 1):
            rk = f"exp3:gemini_s1_native:{cond_name}:view_b:{qid}"
            if rk in completed:
                continue
            res = finder.search(query=query, root_id=str(stdlib_root), top_k=1)
            hit_rel = (
                Path(res.targets[0].node.node_id).relative_to(stdlib_root).as_posix()
                if res.targets
                else "NONE"
            )
            r1 = (hit_rel == expected_rel) if expected_rel else False
            rec = {
                "run_key": rk,
                "exp": "exp3",
                "model": "gemini_s1_native",
                "condition": cond_name,
                "view": "view_b",
                "query_id": qid,
                "stratum": stratum,
                "expected": expected_rel,
                "top1": hit_rel,
                "r1": r1,
                "found_any": bool(res.targets),
                "stopped_by_sprt": res.stopped_by_sprt,
                "api_calls": res.api_calls,
                "leaf_checks": res.leaf_checks,
                "latency_ms": round(res.total_latency_ms, 2),
                "input_tokens": res.total_input_tokens,
                "output_tokens": res.total_output_tokens,
            }
            append_jsonl(log_path, rec)
            completed.add(rk)
            if idx % 10 == 0 or idx == len(all_100):
                print(f"  [{idx:3d}/{len(all_100)}] {cond_name} sprt={res.stopped_by_sprt} calls={res.api_calls}", flush=True)


# ==============================================================================
# Exp 4: 順序履歴の自然言語 bisect 比較
# ==============================================================================
def _build_synthetic_release_history(n: int, change_idx: int) -> Tuple[List[str], List[str]]:
    items: List[str] = []
    labels: List[str] = []
    for i in range(n):
        ver = f"v0.{i + 1}.0"
        labels.append(ver)
        if i < change_idx:
            items.append(
                f"Release {ver}: Legacy synchronous SQLite connection pool; "
                f"median query latency 1800ms under load; single-threaded cursor lock."
            )
        else:
            items.append(
                f"Release {ver}: Introduced non-blocking async connection multiplexer and WAL cache; "
                f"median query latency dropped from 1800ms to 180ms."
            )
    return items, labels


def run_exp4() -> None:
    log_path = LOGS_DIR / "exp4_bisect.jsonl"
    completed = load_completed_keys(log_path)
    api_key = get_api_key()
    query = "Which release introduced the async connection multiplexer that reduced latency from 1800ms to 180ms?"

    models: List[Tuple[str, DecisionClient]] = [
        ("gemini-decision-1", GeminiDecisionClient(api_key=api_key, model="gemini-decision-1", timeout_sec=60.0)),
        ("gemini-3.5-flash-lite", GeminiGenerativeBaselineClient(api_key=api_key, model="gemini-3.5-flash-lite", timeout_sec=60.0)),
    ]
    local_cli = get_local_systemone_client()
    if local_cli is not None:
        models.append(("strands-decider-e2b", local_cli))
    else:
        print("[Exp 4] Local M1 strands-decider-e2b unreachable; skipping local model.", flush=True)

    rng = random.Random(2026)
    trials: List[Tuple[int, int, int]] = []
    for n in (32, 64, 128):
        for t_idx in range(15):
            # 境界 0 や n-1 ばかりに偏らないよう 1 .. n-1 からランダム選択
            change_idx = rng.randint(1, n - 1)
            trials.append((n, t_idx, change_idx))

    for model_name, raw_client in models:
        tracker = TokenTrackingClient(raw_client)
        pbs = ProbabilisticBinarySearch(
            client=tracker,
            error_floor=0.08,
            stop_confidence=0.80,
            max_steps=16,
        )
        print(f"=== [Exp 4] Model: {model_name} (45 trials) ===", flush=True)
        for n, t_idx, change_idx in trials:
            rk = f"exp4:{model_name}:N{n}:t{t_idx:02d}"
            if rk in completed:
                continue
            items, labels = _build_synthetic_release_history(n, change_idx)
            tracker.reset_counters()
            prev_pf = getattr(raw_client, "parse_failures", 0)
            res = pbs.search(query=query, items=items, labels=labels)
            new_pf = getattr(raw_client, "parse_failures", 0) - prev_pf
            pivots = [s.pivot_index for s in res.trace]
            dup_violations = len(pivots) - len(set(pivots))
            rec = {
                "run_key": rk,
                "exp": "exp4",
                "model": model_name,
                "n": n,
                "trial": t_idx,
                "true_index": change_idx,
                "best_index": res.best_index,
                "exact_match": res.best_index == change_idx,
                "steps": res.steps,
                "duplicate_pivot_violations": dup_violations,
                "confidence": round(res.confidence, 4),
                "latency_ms": round(res.total_latency_ms, 2),
                "input_tokens": tracker.total_input_tokens,
                "output_tokens": tracker.total_output_tokens,
                "parse_failures": new_pf,
            }
            append_jsonl(log_path, rec)
            completed.add(rk)
        print(f"  [Exp 4] Completed {model_name}", flush=True)


# ==============================================================================
# Exp 5: noul 並列バッチ文脈依存性の実測（命題 2 補足）
# ==============================================================================
def run_exp5() -> None:
    log_path = LOGS_DIR / "exp5_batch_context.jsonl"
    completed = load_completed_keys(log_path)
    stdlib_root = get_stdlib_root()
    validate_dataset(stdlib_root)
    corpus = collect_stdlib_corpus(stdlib_root)
    adapter = AstSummaryTreeAdapter(stdlib_root, skip_dirs=STDLIB_SKIP_DIRS, allowed_extensions={".py"})
    all_rels = [p.relative_to(stdlib_root).as_posix() for p in corpus]

    rng = random.Random(2026)
    selected_queries = list(SEMANTIC_CASES[:5])
    query_cands: Dict[str, List[str]] = {}
    for qid, _, true_rel in selected_queries:
        distractors = rng.sample([r for r in all_rels if r != true_rel], 29)
        query_cands[qid] = [true_rel] + distractors

    api_key = get_api_key()
    models: List[Tuple[str, DecisionClient]] = [
        ("gemini-decision-1", GeminiDecisionClient(api_key=api_key, model="gemini-decision-1", timeout_sec=30.0)),
    ]
    local_cli = get_local_systemone_client()
    if local_cli is not None:
        models.append(("strands-decider-e2b", local_cli))
    else:
        print("[Exp 5] Local M1 strands-decider-e2b unreachable; skipping local model.", flush=True)

    for model_name, client in models:
        print(f"=== [Exp 5] Model: {model_name} ===", flush=True)
        for qid, query, true_rel in selected_queries:
            base_cands = list(query_cands[qid])
            for perm_idx in range(5):
                rk = f"exp5:{model_name}:batch10x3:{qid}:perm{perm_idx}"
                if rk in completed:
                    continue
                perm = list(base_cands)
                rng.shuffle(perm)
                scores: Dict[str, float] = {}
                total_lat = 0.0
                for start in range(0, 30, 10):
                    batch = perm[start : start + 10]
                    lines = [f"- {i}: {adapter.get_node(str(stdlib_root / rel)).summary}" for i, rel in enumerate(batch)]
                    state = f"Query: {query}\nCurrent Node: stdlib_root\nCandidates:\n" + "\n".join(lines)
                    questions = {
                        f"rel_{i}": {
                            "type": "noul",
                            "instructions": f"Is candidate {i} ({Path(rel).name}) relevant to answering the Query?",
                        }
                        for i, rel in enumerate(batch)
                    }
                    resp = client.decide(state=state, questions=questions)
                    total_lat += resp.latency_ms
                    for i, rel in enumerate(batch):
                        scores[rel] = _extract_noul_prob(resp.answers.get(f"rel_{i}", {}), default=0.5)
                rec = {
                    "run_key": rk,
                    "exp": "exp5",
                    "model": model_name,
                    "query_id": qid,
                    "perm_idx": perm_idx,
                    "true_rel": true_rel,
                    "scores": scores,
                    "latency_ms": round(total_lat, 2),
                }
                append_jsonl(log_path, rec)
                completed.add(rk)


# ==============================================================================
# Exp 4 (Transition Mode): 真の単調変化点二分探索 (git bisect 型)
# ==============================================================================
def _build_monotonic_state_history(n: int, change_idx: int, trial_id: int = 0) -> Tuple[List[str], List[str]]:
    """i < change_idx が旧状態、i >= change_idx が新状態となる現実的な単調リリース履歴を構築する。"""
    items: List[str] = []
    labels: List[str] = []
    svc = f"svc-{trial_id:02d}"
    for i in range(n):
        ver = f"v0.{i + 1}.0"
        labels.append(ver)
        if i < change_idx:
            items.append(
                f"[{svc}] Release {ver}: Legacy synchronous SQLite connection pool; "
                f"median query latency 1800ms under load; single-threaded cursor lock."
            )
        else:
            items.append(
                f"[{svc}] Release {ver}: Non-blocking async connection multiplexer active with WAL cache; "
                f"median query latency 180ms under load."
            )
    return items, labels


def run_exp4_transition() -> None:
    """transition モードによる真の変化点境界二分探索 (N in {32, 64, 128} x 15 = 45 試行)。"""
    log_path = LOGS_DIR / "exp4_transition.jsonl"
    completed = load_completed_keys(log_path)
    api_key = get_api_key()
    query = "Non-blocking async connection multiplexer active with 180ms median latency"

    models: List[Tuple[str, DecisionClient]] = [
        ("gemini-decision-1", GeminiDecisionClient(api_key=api_key, model="gemini-decision-1", timeout_sec=60.0)),
        ("gemini-3.5-flash-lite", GeminiGenerativeBaselineClient(api_key=api_key, model="gemini-3.5-flash-lite", timeout_sec=60.0)),
    ]
    local_cli = get_local_systemone_client()
    if local_cli is not None:
        models.append(("strands-decider-e2b", local_cli))
    else:
        print("[Exp 4 Transition] Local M1 strands-decider-e2b unreachable; skipping.", flush=True)

    rng = random.Random(2026)
    trials: List[Tuple[int, int, int]] = []
    for n in (32, 64, 128):
        for t_idx in range(15):
            change_idx = rng.randint(1, n - 1)
            trials.append((n, t_idx, change_idx))

    for model_name, raw_client in models:
        tracker = TokenTrackingClient(raw_client)
        pbs = ProbabilisticBinarySearch(
            client=tracker,
            error_floor=0.08,
            stop_confidence=0.80,
            max_steps=16,
            mode="transition",
        )
        print(f"=== [Exp 4 Transition] Model: {model_name} (45 trials) ===", flush=True)
        for idx, (n, t_idx, change_idx) in enumerate(trials, 1):
            rk = f"exp4t:{model_name}:N{n}:t{t_idx:02d}"
            if rk in completed:
                continue
            items, labels = _build_monotonic_state_history(n, change_idx, trial_id=t_idx)
            tracker.reset_counters()
            prev_pf = getattr(raw_client, "parse_failures", 0)
            res = pbs.search(query=query, items=items, labels=labels)
            new_pf = getattr(raw_client, "parse_failures", 0) - prev_pf
            pivots = [s.pivot_index for s in res.trace]
            dup_violations = len(pivots) - len(set(pivots))
            rec = {
                "run_key": rk,
                "exp": "exp4_transition",
                "model": model_name,
                "n": n,
                "trial": t_idx,
                "true_index": change_idx,
                "best_index": res.best_index,
                "exact_match": res.best_index == change_idx,
                "steps": res.steps,
                "duplicate_pivot_violations": dup_violations,
                "confidence": round(res.confidence, 4),
                "latency_ms": round(res.total_latency_ms, 2),
                "input_tokens": tracker.total_input_tokens,
                "output_tokens": tracker.total_output_tokens,
                "parse_failures": new_pf,
            }
            append_jsonl(log_path, rec)
            completed.add(rk)
            if idx % 15 == 0:
                print(f"  [Exp 4 Transition] {model_name} {idx}/45 done (last match={res.best_index == change_idx}, steps={res.steps})", flush=True)
            if model_name == "gemini-decision-1":
                time.sleep(1.5)


# ==============================================================================
# Exp 6: ファイル名完全匿名化アブレーション（事前学習汚染排除・高rho vs 低rho）
# ==============================================================================
class MaskedTreeAdapter:
    """ディレクトリ名・ファイル名を mod_XXX.py / dir_XXX へ完全匿名化するアダプタ。

    事前学習知識（モジュール名の記憶）を 100% 遮断し、ノード要約（生先頭1行 vs AST要約）
    のみの情報量差（観測不透明率 rho）が探索精度へ与える純粋な影響を計測する。
    """

    def __init__(self, inner: FileSystemTreeAdapter, root_path: Path, use_ast: bool) -> None:
        self._inner = inner
        self._root = root_path.resolve()
        self._use_ast = use_ast
        self._alias_map: Dict[str, str] = {}
        self._build_aliases()

    def _build_aliases(self) -> None:
        all_paths: List[Path] = [self._root]
        for p in sorted(self._root.rglob("*")):
            rel_parts = set(p.relative_to(self._root).parts)
            if rel_parts & STDLIB_SKIP_DIRS:
                continue
            if p.is_dir() and not p.name.startswith("."):
                all_paths.append(p.resolve())
            elif p.is_file() and p.suffix.lower() == ".py":
                all_paths.append(p.resolve())
        rng = random.Random(2026)
        dirs = [p for p in all_paths if p != self._root and p.is_dir()]
        files = [p for p in all_paths if p.is_file()]
        rng.shuffle(dirs)
        rng.shuffle(files)
        self._alias_map[str(self._root)] = "root_dir"
        for idx, d in enumerate(dirs, 1):
            self._alias_map[str(d)] = f"dir_{idx:03d}"
        for idx, f in enumerate(files, 1):
            self._alias_map[str(f)] = f"mod_{idx:04d}.py"

    def _alias(self, node_id: str) -> str:
        resolved = str(Path(node_id).resolve())
        return self._alias_map.get(resolved, "item_unknown")

    def get_node(self, node_id: str) -> TreeNode:
        raw = self._inner.get_node(node_id)
        alias = self._alias(raw.node_id)
        if raw.is_leaf:
            # 元のファイル名プレフィックスを完全剥離し、中身由来のテキストのみを残す
            body = raw.summary.split(": ", 1)[1] if ": " in raw.summary else ""
            # 要約テキスト中にファイル名 stem が出現していた場合はマスク
            stem = Path(raw.node_id).stem
            if stem and stem != "__init__" and len(stem) >= 3:
                body = re.sub(rf"\b{re.escape(stem)}\b", "<mod>", body, flags=re.IGNORECASE)
            summary = f"File {alias}: {body}" if body else f"File {alias}"
        else:
            # ディレクトリ名や含まれる実ファイル名一覧をすべてマスク
            if self._use_ast:
                init_p = Path(raw.node_id) / "__init__.py"
                doc = ""
                if init_p.is_file():
                    init_node = self._inner.get_node(str(init_p))
                    if ": " in init_node.summary:
                        doc = init_node.summary.split(": ", 1)[1]
                parent_name = Path(raw.node_id).name
                if parent_name and len(parent_name) >= 3:
                    doc = re.sub(rf"\b{re.escape(parent_name)}\b", "<pkg>", doc, flags=re.IGNORECASE)
                summary = f"Dir {alias}: {doc}" if doc else f"Dir {alias}"
            else:
                summary = f"Dir {alias}"
        return TreeNode(node_id=raw.node_id, label=alias, summary=summary, is_leaf=raw.is_leaf)

    def get_children(self, node_id: str) -> List[TreeNode]:
        raw_children = self._inner.get_children(node_id)
        return [self.get_node(c.node_id) for c in raw_children]

    def read_leaf_content(self, node_id: str, max_chars: int = 3000) -> str:
        return self._inner.read_leaf_content(node_id, max_chars=max_chars)


def run_exp6_masked_ablation() -> None:
    """ファイル名完全匿名化アブレーション（Masked View A vs Masked View B, 40 正例）。"""
    log_path = LOGS_DIR / "exp6_masked_ablation.jsonl"
    completed = load_completed_keys(log_path)
    stdlib_root = get_stdlib_root()
    validate_dataset(stdlib_root)
    api_key = get_api_key()
    client = GeminiDecisionClient(api_key=api_key, model="gemini-decision-1", timeout_sec=60.0)

    cases_40 = (
        [(qid, q, rel, "lexical") for qid, q, rel in LEXICAL_CASES[:20]]
        + [(qid, q, rel, "semantic") for qid, q, rel in SEMANTIC_CASES[:20]]
    )

    raw_a = FileSystemTreeAdapter(stdlib_root, skip_dirs=STDLIB_SKIP_DIRS, allowed_extensions={".py"})
    raw_b = AstSummaryTreeAdapter(stdlib_root, skip_dirs=STDLIB_SKIP_DIRS, allowed_extensions={".py"})
    masked_a = MaskedTreeAdapter(raw_a, stdlib_root, use_ast=False)
    masked_b = MaskedTreeAdapter(raw_b, stdlib_root, use_ast=True)

    for view_name, adapter in (("masked_view_a", masked_a), ("masked_view_b", masked_b)):
        print(f"=== [Exp 6] gemini_s1_native ({view_name}, n={len(cases_40)}) ===", flush=True)
        finder = Pathfinder(
            client=client,
            adapter=adapter,
            temperature=1.0,
            stop_threshold=0.70,
            max_expansions=8,
            max_depth=4,
            choice_batch_size=255,
            scoring_mode="normalized",
        )
        for idx, (qid, query, expected_rel, stratum) in enumerate(cases_40, 1):
            rk = f"exp6:gemini_s1_native:{view_name}:{qid}"
            if rk in completed:
                continue
            res = finder.search(query=query, root_id=str(stdlib_root), top_k=1)
            hit_rel = (
                Path(res.targets[0].node.node_id).relative_to(stdlib_root).as_posix()
                if res.targets
                else "NONE"
            )
            r1 = hit_rel == expected_rel
            rec = {
                "run_key": rk,
                "exp": "exp6",
                "model": "gemini_s1_native",
                "view": view_name,
                "query_id": qid,
                "stratum": stratum,
                "expected": expected_rel,
                "top1": hit_rel,
                "r1": r1,
                "latency_ms": round(res.total_latency_ms, 2),
                "expansions": res.expansions,
                "leaf_checks": res.leaf_checks,
                "api_calls": res.api_calls,
                "input_tokens": res.total_input_tokens,
                "output_tokens": res.total_output_tokens,
            }
            append_jsonl(log_path, rec)
            completed.add(rk)
            print(
                f"  [{idx:2d}/{len(cases_40)}] {view_name} {qid} -> {hit_rel} (r1={r1}, calls={res.api_calls}, ms={res.total_latency_ms:.0f})",
                flush=True,
            )


# ==============================================================================
# Summarize: 統計検定・集計 JSON 出力
# ==============================================================================
def _mean(xs: Sequence[float]) -> float:
    return sum(xs) / len(xs) if xs else 0.0


def _percentile(xs: Sequence[float], p: float) -> float:
    if not xs:
        return 0.0
    s = sorted(xs)
    idx = (len(s) - 1) * p
    lo = int(math.floor(idx))
    hi = int(math.ceil(idx))
    if lo == hi:
        return s[lo]
    return s[lo] + (s[hi] - s[lo]) * (idx - lo)


def _kendall_tau(xs: Sequence[float], ys: Sequence[float]) -> float:
    n = len(xs)
    if n < 2:
        return 0.0
    concordant = 0
    discordant = 0
    for i in range(n):
        for j in range(i + 1, n):
            dx = xs[i] - xs[j]
            dy = ys[i] - ys[j]
            prod = dx * dy
            if prod > 0:
                concordant += 1
            elif prod < 0:
                discordant += 1
    denom = concordant + discordant
    return (concordant - discordant) / denom if denom > 0 else 0.0


def _estimate_cost_per_1k(model_name: str, avg_in: float, avg_out: float) -> float:
    """2026年12月時点の参考単価に基づく 1,000 クエリあたり推定費用 ($)。"""
    # gemini-decision-1: $0.10 / 1M input tokens (output=0)
    # gemini-3.5-flash-lite: $0.10 / 1M input tokens, $0.40 / 1M output tokens
    if "flash-lite" in model_name or "llm" in model_name:
        return round((avg_in * 0.10 + avg_out * 0.40) / 1000.0, 4)
    if "local" in model_name or "strands" in model_name:
        return 0.0
    return round((avg_in * 0.10) / 1000.0, 4)


def run_summarize() -> None:
    summary: Dict[str, Any] = {
        "pricing_note": "Reference API costs based on Dec 2026 rates ($0.10/1M input for S1 & Flash-Lite, $0.40/1M output for Flash-Lite; local M1=$0).",
    }

    # --- Exp 1 ---
    exp1_rows = load_jsonl_records(LOGS_DIR / "exp1_calibration.jsonl")
    exp1_out: Dict[str, Any] = {}
    exp1_models = sorted({r["model"] for r in exp1_rows})
    for m in exp1_models:
        m_rows = [r for r in exp1_rows if r["model"] == m]
        probs = [float(r["prob"]) for r in m_rows]
        labels = [int(r["label"]) for r in m_rows]
        ece, _ = compute_ece(probs, labels, num_bins=10)
        brier = compute_brier_score(probs, labels)
        lats = [float(r["latency_ms"]) for r in m_rows]
        in_toks = [int(r["input_tokens"]) for r in m_rows]
        out_toks = [int(r["output_tokens"]) for r in m_rows]
        pf = sum(1 for r in m_rows if r.get("parse_failed"))
        by_task: Dict[str, Any] = {}
        for t_name in ("leaf", "branch"):
            t_rows = [r for r in m_rows if r.get("task") == t_name]
            if not t_rows:
                continue
            t_probs = [float(r["prob"]) for r in t_rows]
            t_labels = [int(r["label"]) for r in t_rows]
            t_ece, _ = compute_ece(t_probs, t_labels, num_bins=10)
            t_brier = compute_brier_score(t_probs, t_labels)
            if t_name == "leaf":
                t_acc = sum(1 for r in t_rows if (float(r["prob"]) >= 0.5) == bool(r["label"])) / len(t_rows)
            else:
                t_acc = sum(int(r["label"]) for r in t_rows) / len(t_rows)
            by_task[t_name] = {
                "n": len(t_rows),
                "accuracy": round(t_acc, 4),
                "ece": round(t_ece, 4),
                "brier_score": round(t_brier, 4),
            }
        exp1_out[m] = {
            "n_judgments": len(m_rows),
            "ece": round(ece, 4),
            "brier_score": round(brier, 4),
            "by_task": by_task,
            "mean_latency_ms": round(_mean(lats), 2),
            "p50_latency_ms": round(_percentile(lats, 0.50), 2),
            "p95_latency_ms": round(_percentile(lats, 0.95), 2),
            "total_input_tokens": sum(in_toks),
            "total_output_tokens": sum(out_toks),
            "mean_input_tokens": round(_mean(in_toks), 1),
            "mean_output_tokens": round(_mean(out_toks), 1),
            "parse_failures": pf,
            "est_cost_per_1k_usd": _estimate_cost_per_1k(m, _mean(in_toks), _mean(out_toks)),
        }
    summary["exp1"] = exp1_out

    # --- Exp 2 ---
    exp2_rows = load_jsonl_records(LOGS_DIR / "exp2_tree.jsonl")
    exp2_groups: Dict[str, Any] = {}
    combos = sorted({(r["model"], r["condition"], r["view"]) for r in exp2_rows})
    for m, cond, view in combos:
        key = f"{m}:{cond}:{view}"
        sub = [r for r in exp2_rows if r["model"] == m and r["condition"] == cond and r["view"] == view]
        pos_sub = [r for r in sub if r["stratum"] in ("lexical", "semantic")]
        lex_sub = [r for r in sub if r["stratum"] == "lexical"]
        sem_sub = [r for r in sub if r["stratum"] == "semantic"]
        neg_sub = [r for r in sub if r["stratum"] == "negative"]

        def _acc_block(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
            n = len(rows)
            if n == 0:
                return {"n": 0, "r1": 0.0, "r1_ci95": [0.0, 0.0], "r3": 0.0, "r3_ci95": [0.0, 0.0]}
            k1 = sum(1 for r in rows if r["r1"])
            k3 = sum(1 for r in rows if r["r3"])
            lo1, hi1 = clopper_pearson_ci(k1, n)
            lo3, hi3 = clopper_pearson_ci(k3, n)
            return {
                "n": n,
                "r1": round(k1 / n, 4),
                "r1_hits": k1,
                "r1_ci95": [round(lo1, 4), round(hi1, 4)],
                "r3": round(k3 / n, 4),
                "r3_hits": k3,
                "r3_ci95": [round(lo3, 4), round(hi3, 4)],
            }

        lats = [float(r["latency_ms"]) for r in sub]
        lat_lo, lat_hi = bootstrap_ci(lats) if lats else (0.0, 0.0)
        pos_lats = [float(r["latency_ms"]) for r in pos_sub]
        pos_lat_lo, pos_lat_hi = bootstrap_ci(pos_lats) if pos_lats else (0.0, 0.0)
        neg_lats = [float(r["latency_ms"]) for r in neg_sub]
        in_toks = [int(r["input_tokens"]) for r in sub]
        out_toks = [int(r["output_tokens"]) for r in sub]
        pos_in_toks = [int(r["input_tokens"]) for r in pos_sub]
        pos_out_toks = [int(r["output_tokens"]) for r in pos_sub]
        calls = [int(r["api_calls"]) for r in sub]
        pos_calls = [int(r["api_calls"]) for r in pos_sub]
        neg_calls = [int(r["api_calls"]) for r in neg_sub]
        exps = [int(r["expansions"]) for r in sub]
        lcks = [int(r["leaf_checks"]) for r in sub]
        build_ms = float(sub[0].get("build_ms", 0.0)) if sub else 0.0

        exp2_groups[key] = {
            "total_queries": len(sub),
            "positive": _acc_block(pos_sub),
            "lexical": _acc_block(lex_sub),
            "semantic": _acc_block(sem_sub),
            "negative_false_positives": sum(1 for r in neg_sub if r.get("top1", "NONE") != "NONE"),
            "negative_n": len(neg_sub),
            "build_ms": round(build_ms, 2),
            "mean_latency_ms": round(_mean(lats), 2),
            "latency_ci95": [round(lat_lo, 2), round(lat_hi, 2)],
            "positive_mean_latency_ms": round(_mean(pos_lats), 2),
            "positive_latency_ci95": [round(pos_lat_lo, 2), round(pos_lat_hi, 2)],
            "negative_mean_latency_ms": round(_mean(neg_lats), 2),
            "mean_expansions": round(_mean(exps), 2),
            "mean_leaf_checks": round(_mean(lcks), 2),
            "mean_api_calls": round(_mean(calls), 2),
            "positive_mean_api_calls": round(_mean(pos_calls), 2),
            "negative_mean_api_calls": round(_mean(neg_calls), 2),
            "mean_input_tokens": round(_mean(in_toks), 1),
            "mean_output_tokens": round(_mean(out_toks), 1),
            "positive_mean_input_tokens": round(_mean(pos_in_toks), 1),
            "positive_mean_output_tokens": round(_mean(pos_out_toks), 1),
            "total_input_tokens": sum(in_toks),
            "total_output_tokens": sum(out_toks),
            "parse_failures": sum(int(r.get("parse_failures", 0)) for r in sub),
            "est_cost_per_1k_usd": _estimate_cost_per_1k(m, _mean(in_toks), _mean(out_toks)),
            "positive_est_cost_per_1k_usd": _estimate_cost_per_1k(m, _mean(pos_in_toks), _mean(pos_out_toks)),
        }

    # ペア検定 & Q*
    pair_tests: Dict[str, Any] = {}

    def _add_pair_test(label: str, key_a: str, key_b: str) -> None:
        map_a = {
            r["query_id"]: r
            for r in exp2_rows
            if f"{r['model']}:{r['condition']}:{r['view']}" == key_a and r["stratum"] in ("lexical", "semantic")
        }
        map_b = {
            r["query_id"]: r
            for r in exp2_rows
            if f"{r['model']}:{r['condition']}:{r['view']}" == key_b and r["stratum"] in ("lexical", "semantic")
        }
        common = sorted(set(map_a) & set(map_b))
        if not common:
            return
        a_r1 = [bool(map_a[q]["r1"]) for q in common]
        b_r1 = [bool(map_b[q]["r1"]) for q in common]
        a_lat = [float(map_a[q]["latency_ms"]) for q in common]
        b_lat = [float(map_b[q]["latency_ms"]) for q in common]
        mc = mcnemar_exact_test(a_r1, b_r1)
        wx = wilcoxon_signed_rank_test(a_lat, b_lat)
        pair_tests[label] = {
            "n_common": len(common),
            "mcnemar_r1_p": round(mc["p_value"], 6),
            "a_only": int(mc["a_only"]),
            "b_only": int(mc["b_only"]),
            "wilcoxon_latency_p": round(wx["p_value"], 6),
        }

    _add_pair_test("s1_native_viewB_vs_viewA", "gemini_s1_native:condB_native255:view_b", "gemini_s1_native:condB_native255:view_a")
    _add_pair_test("s1_native_viewB_vs_fts5", "gemini_s1_native:condB_native255:view_b", "sqlite_fts5:nonai:full")
    _add_pair_test("s1_native_viewB_vs_tfidf", "gemini_s1_native:condB_native255:view_b", "tfidf_vector_rag:nonai:full")
    _add_pair_test("s1_native_viewB_vs_dense_rag", "gemini_s1_native:condB_native255:view_b", "dense_embedding_rag:dense_emb:full")
    _add_pair_test("s1_native_viewB_vs_hybrid_rrf", "gemini_s1_native:condB_native255:view_b", "hybrid_dense_fts5_rrf:dense_emb:full")
    _add_pair_test("s1_condA_vs_llm_condA", "gemini_s1_condA:condA_m12_n10:view_b", "gemini_llm_condA:condA_m12_n10:view_b")
    _add_pair_test("s1_native_vs_llm_native", "gemini_s1_native:condB_native255:view_b", "gemini_llm_native:condB_native255:view_b")
    _add_pair_test("s1_native_vs_llm_sparse", "gemini_s1_native:condB_native255:view_b", "gemini_llm_sparse:condC_sparse_top5:view_b")
    _add_pair_test("llm_sparse_vs_llm_native", "gemini_llm_sparse:condC_sparse_top5:view_b", "gemini_llm_native:condB_native255:view_b")

    # Exp 3 先行読み込み（SPRT あり平均遅延を Q* へ正確に反映するため）
    exp3_rows = load_jsonl_records(LOGS_DIR / "exp3_sprt.jsonl")
    sprt_agg_rows = [r for r in exp3_rows if r["condition"] == "sprt_aggressive"]
    t_sys1_sprt_all = _mean([float(r["latency_ms"]) for r in sprt_agg_rows]) if sprt_agg_rows else 0.0

    break_even: Dict[str, Any] = {}
    if "gemini_s1_native:condB_native255:view_b" in exp2_groups:
        t_sys1_pos = exp2_groups["gemini_s1_native:condB_native255:view_b"]["positive_mean_latency_ms"]
        for rag_key in (
            "sqlite_fts5:nonai:full",
            "tfidf_vector_rag:nonai:full",
            "dense_embedding_rag:dense_emb:full",
            "hybrid_dense_fts5_rrf:dense_emb:full",
        ):
            if rag_key in exp2_groups:
                t_build = exp2_groups[rag_key]["build_ms"]
                t_rag = exp2_groups[rag_key]["positive_mean_latency_ms"]
                break_even[f"pos_only_vs_{rag_key.split(':')[0]}"] = round(
                    t_build / max(t_sys1_pos - t_rag, 1e-6), 4
                )
                if t_sys1_sprt_all > 0.0:
                    break_even[f"sprt_all100_vs_{rag_key.split(':')[0]}"] = round(
                        t_build / max(t_sys1_sprt_all - t_rag, 1e-6), 4
                    )

    summary["exp2"] = {
        "groups": exp2_groups,
        "paired_tests": pair_tests,
        "break_even_queries_q_star": break_even,
    }

    # --- Exp 3 ---
    no_sprt_rows = [
        r for r in exp2_rows
        if r["model"] == "gemini_s1_native" and r["condition"] == "condB_native255" and r["view"] == "view_b"
    ]
    exp3_out: Dict[str, Any] = {}
    levels = [("no_sprt", no_sprt_rows)] + [
        (c, [r for r in exp3_rows if r["condition"] == c])
        for c in ("sprt_conservative", "sprt_aggressive")
    ]
    base_neg_calls = [int(r["api_calls"]) for r in no_sprt_rows if r["stratum"] == "negative"]
    base_neg_mean = _mean(base_neg_calls) or 1.0
    neg_map_base = {r["query_id"]: int(r["api_calls"]) for r in no_sprt_rows if r["stratum"] == "negative"}

    for lvl, rows in levels:
        pos = [r for r in rows if r["stratum"] in ("lexical", "semantic")]
        neg = [r for r in rows if r["stratum"] == "negative"]
        pos_r1 = sum(1 for r in pos if r["r1"]) / len(pos) if pos else 0.0
        pos_frr = sum(1 for r in pos if r.get("stopped_by_sprt")) / len(pos) if pos else 0.0
        neg_early = sum(1 for r in neg if r.get("stopped_by_sprt")) / len(neg) if neg else 0.0
        neg_fp = sum(1 for r in neg if r.get("top1", "NONE") != "NONE") / len(neg) if neg else 0.0
        neg_calls = [int(r["api_calls"]) for r in neg]
        neg_mean_calls = _mean(neg_calls)
        red_pct = (1.0 - (neg_mean_calls / base_neg_mean)) * 100.0 if neg else 0.0

        wx_p = 1.0
        if lvl != "no_sprt" and neg:
            common_neg = sorted(set(neg_map_base) & {r["query_id"] for r in neg})
            if common_neg:
                cur_map = {r["query_id"]: int(r["api_calls"]) for r in neg}
                wx = wilcoxon_signed_rank_test(
                    [float(neg_map_base[q]) for q in common_neg],
                    [float(cur_map[q]) for q in common_neg],
                )
                wx_p = wx["p_value"]

        exp3_out[lvl] = {
            "pos_n": len(pos),
            "neg_n": len(neg),
            "pos_r1": round(pos_r1, 4),
            "pos_frr": round(pos_frr, 4),
            "neg_early_stop_rate": round(neg_early, 4),
            "neg_false_positive_rate": round(neg_fp, 4),
            "neg_mean_api_calls": round(neg_mean_calls, 2),
            "neg_api_reduction_pct": round(red_pct, 2),
            "mean_latency_ms": round(_mean([float(r["latency_ms"]) for r in rows]), 2),
            "pos_mean_latency_ms": round(_mean([float(r["latency_ms"]) for r in pos]), 2),
            "neg_mean_latency_ms": round(_mean([float(r["latency_ms"]) for r in neg]), 2),
            "wilcoxon_vs_no_sprt_p": round(wx_p, 6),
        }
    summary["exp3"] = exp3_out

    # --- Exp 4 (Transition Mode = Primary, Point Mode = Ablation) ---
    def _summarize_exp4_file(path: Path) -> Dict[str, Any]:
        rows = load_jsonl_records(path)
        m_res: Dict[str, Any] = {}
        for m in sorted({r["model"] for r in rows}):
            m_out: Dict[str, Any] = {}
            for n in (32, 64, 128):
                sub = [r for r in rows if r["model"] == m and int(r["n"]) == n]
                if not sub:
                    continue
                em = sum(1 for r in sub if r["exact_match"]) / len(sub)
                m_out[f"N_{n}"] = {
                    "n_trials": len(sub),
                    "exact_match_rate": round(em, 4),
                    "mean_steps": round(_mean([float(r["steps"]) for r in sub]), 2),
                    "log2_n": round(math.log2(n), 2),
                    "duplicate_pivot_violations": sum(int(r["duplicate_pivot_violations"]) for r in sub),
                    "mean_latency_ms": round(_mean([float(r["latency_ms"]) for r in sub]), 2),
                    "total_input_tokens": sum(int(r["input_tokens"]) for r in sub),
                    "total_output_tokens": sum(int(r["output_tokens"]) for r in sub),
                    "parse_failures": sum(int(r["parse_failures"]) for r in sub),
                }
            m_res[m] = m_out
        tests: Dict[str, Any] = {}
        s1_map = {(int(r["n"]), int(r["trial"])): r for r in rows if r["model"] == "gemini-decision-1"}
        llm_map = {(int(r["n"]), int(r["trial"])): r for r in rows if r["model"] == "gemini-3.5-flash-lite"}
        common4 = sorted(set(s1_map) & set(llm_map))
        if common4:
            mc4 = mcnemar_exact_test(
                [bool(s1_map[k]["exact_match"]) for k in common4],
                [bool(llm_map[k]["exact_match"]) for k in common4],
            )
            wx4 = wilcoxon_signed_rank_test(
                [float(s1_map[k]["latency_ms"]) for k in common4],
                [float(llm_map[k]["latency_ms"]) for k in common4],
            )
            tests["gemini_s1_vs_llm"] = {
                "n_common": len(common4),
                "mcnemar_exact_match_p": round(mc4["p_value"], 6),
                "wilcoxon_latency_p": round(wx4["p_value"], 6),
            }
        return {"models": m_res, "paired_tests": tests}

    exp4_trans_path = LOGS_DIR / "exp4_transition.jsonl"
    if exp4_trans_path.is_file():
        summary["exp4"] = _summarize_exp4_file(exp4_trans_path)
        summary["exp4_point_ablation"] = _summarize_exp4_file(LOGS_DIR / "exp4_bisect.jsonl")
    else:
        summary["exp4"] = _summarize_exp4_file(LOGS_DIR / "exp4_bisect.jsonl")

    # --- Exp 5 ---
    exp5_rows = load_jsonl_records(LOGS_DIR / "exp5_batch_context.jsonl")
    exp5_out: Dict[str, Any] = {}
    for m in sorted({r["model"] for r in exp5_rows}):
        m_rows = [r for r in exp5_rows if r["model"] == m]
        qids = sorted({r["query_id"] for r in m_rows})
        all_stds: List[float] = []
        all_taus: List[float] = []
        for qid in qids:
            q_perms = sorted([r for r in m_rows if r["query_id"] == qid], key=lambda x: int(x["perm_idx"]))
            if len(q_perms) < 2:
                continue
            cands = sorted(q_perms[0]["scores"].keys())
            for c in cands:
                vals = [float(p["scores"][c]) for p in q_perms]
                mu = _mean(vals)
                var = sum((v - mu) ** 2 for v in vals) / len(vals)
                all_stds.append(math.sqrt(var))
            for i in range(len(q_perms)):
                for j in range(i + 1, len(q_perms)):
                    v1 = [float(q_perms[i]["scores"][c]) for c in cands]
                    v2 = [float(q_perms[j]["scores"][c]) for c in cands]
                    all_taus.append(_kendall_tau(v1, v2))
        exp5_out[m] = {
            "n_queries": len(qids),
            "n_perms_per_query": 5,
            "mean_sigma_ctx": round(_mean(all_stds), 4),
            "mean_kendall_tau": round(_mean(all_taus), 4),
        }
    summary["exp5"] = exp5_out

    # --- Exp 6 (Filename-Masked Ablation) ---
    exp6_rows = load_jsonl_records(LOGS_DIR / "exp6_masked_ablation.jsonl")
    if exp6_rows:
        exp6_views: Dict[str, Any] = {}
        for v in ("masked_view_a", "masked_view_b"):
            sub = [r for r in exp6_rows if r["view"] == v]
            if not sub:
                continue
            lex = [r for r in sub if r["stratum"] == "lexical"]
            sem = [r for r in sub if r["stratum"] == "semantic"]
            k = sum(1 for r in sub if r["r1"])
            lo, hi = clopper_pearson_ci(k, len(sub))
            exp6_views[v] = {
                "n": len(sub),
                "r1": round(k / len(sub), 4),
                "r1_hits": k,
                "r1_ci95": [round(lo, 4), round(hi, 4)],
                "lexical_r1": round(sum(1 for r in lex if r["r1"]) / len(lex), 4) if lex else 0.0,
                "semantic_r1": round(sum(1 for r in sem if r["r1"]) / len(sem), 4) if sem else 0.0,
                "mean_latency_ms": round(_mean([float(r["latency_ms"]) for r in sub]), 2),
                "mean_api_calls": round(_mean([int(r["api_calls"]) for r in sub]), 2),
                "mean_expansions": round(_mean([int(r["expansions"]) for r in sub]), 2),
            }
        map_a = {r["query_id"]: r for r in exp6_rows if r["view"] == "masked_view_a"}
        map_b = {r["query_id"]: r for r in exp6_rows if r["view"] == "masked_view_b"}
        common6 = sorted(set(map_a) & set(map_b))
        exp6_test: Dict[str, Any] = {}
        if common6:
            mc6 = mcnemar_exact_test(
                [bool(map_b[q]["r1"]) for q in common6],
                [bool(map_a[q]["r1"]) for q in common6],
            )
            wx6 = wilcoxon_signed_rank_test(
                [float(map_b[q]["latency_ms"]) for q in common6],
                [float(map_a[q]["latency_ms"]) for q in common6],
            )
            exp6_test = {
                "n_common": len(common6),
                "mcnemar_viewB_vs_viewA_p": round(mc6["p_value"], 6),
                "viewB_only_hits": int(mc6["a_only"]),
                "viewA_only_hits": int(mc6["b_only"]),
                "wilcoxon_latency_p": round(wx6["p_value"], 6),
            }
        summary["exp6_masked_ablation"] = {"views": exp6_views, "paired_test": exp6_test}

    SUMMARY_PATH.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[Summarize] Wrote {SUMMARY_PATH}", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="System 1 Pathfinder Revalidation Suite (Exp 1-6)")
    parser.add_argument(
        "--exp",
        required=True,
        choices=["exp1", "exp2", "exp3", "exp4", "exp4_transition", "exp5", "exp6", "summarize"],
    )
    parser.add_argument(
        "--models",
        type=str,
        default="baselines,gemini_s1_native",
        help="Comma-separated model groups for exp2",
    )
    args = parser.parse_args()

    if args.exp == "exp1":
        run_exp1()
    elif args.exp == "exp2":
        groups = [g.strip() for g in args.models.split(",") if g.strip()]
        run_exp2(groups)
    elif args.exp == "exp3":
        run_exp3()
    elif args.exp == "exp4":
        run_exp4()
    elif args.exp == "exp4_transition":
        run_exp4_transition()
    elif args.exp == "exp5":
        run_exp5()
    elif args.exp == "exp6":
        run_exp6_masked_ablation()
    elif args.exp == "summarize":
        run_summarize()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
