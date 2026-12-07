"""Step 2 公開大規模 OSS コーパスベンチマーク（Python 標準ライブラリ 534 ファイル / N=40 問）。

外部ネットワーク不要で誰でも 100% 再現可能な Python 標準ライブラリ木（site-packages・test 除外）
を探索対象とし、テストクエリ自己汚染ゼロの条件で以下を計測する：
1. 正例 28 問（自然文・意図ベースクエリ）での 4 手法比較:
   - Brute-Force Grep
   - SQLite FTS5 (BM25)
   - TF-IDF Vector RAG
   - System 1 Pathfinder (normalized モード, 179 分岐ルートでの並列 noul グローバル正規化)
2. 負例 12 問（全体 40 問中 30%: 標準ライブラリに存在しない架空機能）での Beta 密度比 SPRT 早期打ち切り効果:
   - SPRT なし vs Beta SPRT ありの API 呼出削減数・レイテンシ削減・正例誤打ち切り率 (False Rejection Rate)
3. 統計検定:
   - 二値 Recall@1 / Recall@3: Clopper-Pearson 95% CI + McNemar 正確検定
   - 連続指標（レイテンシ・API 呼出数）: Bootstrap 95% CI + Wilcoxon 符号順位検定
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Set, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from systemone_pathfinder.baselines import (
    BruteForceGrepBaseline,
    SQLiteFTS5Baseline,
    TfidfVectorBaseline,
)
from systemone_pathfinder.client import SystemOneHttpClient
from systemone_pathfinder.config import load_config
from systemone_pathfinder.sprt import SPRTMonitor
from systemone_pathfinder.stats import (
    bootstrap_ci,
    clopper_pearson_ci,
    mcnemar_exact_test,
    wilcoxon_signed_rank_test,
)
from systemone_pathfinder.tree_search import FileSystemTreeAdapter, Pathfinder

STDLIB_SKIP_DIRS: Set[str] = {
    "site-packages",
    "__pycache__",
    "test",
    "tests",
    "idlelib",
    "tkinter",
    "turtledemo",
    "ensurepip",
    "venv",
    "__phello__",
    "_pyrepl",
    "lib2to3",
}

# 正例 28 問: (自然文・意図ベースクエリ, 相対正解パス)
POSITIVE_CASES: List[Tuple[str, str]] = [
    ("Asynchronous task scheduling, coroutines, and Future management in event loops", "asyncio/tasks.py"),
    ("Async network socket stream reader and writer abstractions", "asyncio/streams.py"),
    ("Specialized container datatypes like deque, Counter, and OrderedDict", "collections/__init__.py"),
    ("Thread pool executor for concurrent asynchronous worker execution", "concurrent/futures/thread.py"),
    ("Process pool executor for parallel CPU-bound execution across processes", "concurrent/futures/process.py"),
    ("Reading and writing comma-separated tabular data files", "csv.py"),
    ("Calendar dates, times, timestamps, and timedelta arithmetic", "datetime.py"),
    ("Constructing plain text MIME email message bodies", "email/mime/text.py"),
    ("Parsing raw email headers and message payloads from strings or bytes", "email/parser.py"),
    ("Compressing and decompressing gzip archive files", "gzip.py"),
    ("Cryptographic message digests such as SHA-256 and MD5", "hashlib.py"),
    ("Streaming event-driven HTML and XHTML markup parser", "html/parser.py"),
    ("Low-level HTTP protocol client connection and request sending", "http/client.py"),
    ("Simple built-in HTTP web server and request handler classes", "http/server.py"),
    ("HTTP state management and Set-Cookie header parsing utilities", "http/cookies.py"),
    ("Inspecting installed package metadata, versions, and entry points", "importlib/metadata/__init__.py"),
    ("Deserializing JSON strings into Python objects and custom decoders", "json/decoder.py"),
    ("Serializing Python data structures into JSON formatted text", "json/encoder.py"),
    ("Rotating file handlers, socket handlers, and SMTP handlers for logging", "logging/handlers.py"),
    ("Worker process pool with map and apply_async for multiprocessing", "multiprocessing/pool.py"),
    ("Object-oriented local filesystem paths with Posix and Windows variants", "pathlib/_local.py"),
    ("Regular expression pattern compilation and string matching", "re/__init__.py"),
    ("DB-API 2.0 interface for embedded relational SQL databases", "sqlite3/dbapi2.py"),
    ("Spawning external OS child processes and capturing stdout/stderr pipes", "subprocess.py"),
    ("Reading and writing POSIX tar archives with optional compression", "tarfile.py"),
    ("Base TestCase class with assertion methods for unit testing", "unittest/case.py"),
    ("Splitting, joining, and percent-encoding URL components", "urllib/parse.py"),
    ("Opening URLs and fetching web resources with HTTP openers", "urllib/request.py"),
]

# 負例 12 問 (30%): Python 標準ライブラリに存在しない機能
NEGATIVE_CASES: List[str] = [
    "CUDA GPU tensor kernel scheduler for distributed transformer matrix multiplication",
    "Kubernetes pod autoscaling controller communicating over gRPC",
    "React virtual DOM reconciliation and JSX fiber tree renderer",
    "PostgreSQL B-tree WAL replication and MVCC vacuum daemon",
    "WebGL shader compiler and 3D raymarching scene graph engine",
    "Bluetooth Low Energy GATT characteristic peripheral broadcaster",
    "Bitcoin secp256k1 elliptic curve mining and UTXO mempool validator",
    "Apache Kafka partition rebalancing and ZooKeeper consumer group coordinator",
    "TensorRT INT8 quantization calibration and ONNX graph fusion optimizer",
    "iOS SwiftUI Metal render pipeline and CoreML neural engine bridge",
    "Redis Cluster hash slot migration and Raft consensus log engine",
    "Terraform HCL state locking backend for AWS S3 and DynamoDB",
]


def main() -> None:
    project_root = Path(__file__).resolve().parent.parent
    cfg = load_config(project_root)
    client = SystemOneHttpClient(
        endpoint=cfg.endpoint,
        model=cfg.model,
        api_key=cfg.api_key,
        timeout_sec=15.0,
    )
    if not client.health_check():
        raise SystemExit(f"Endpoint unreachable: {cfg.endpoint}")

    stdlib_root = (Path(sys.executable).parent / "Lib").resolve()
    if not stdlib_root.is_dir():
        raise SystemExit(f"Python stdlib Lib directory not found: {stdlib_root}")

    exts = {".py"}
    grep_base = BruteForceGrepBaseline(stdlib_root, exclude_files=set())
    # Baseline クラスが skip_dirs を直接持たないため、collect 時のフィルタと同等に adapter 側と整合
    # ※ baselines.py の collect_target_files は DEFAULT_SKIP_DIRS を使うため、ここでは専用ラッパではなく
    #    stdlib_root 用に skip_dirs を渡せるよう一時的に拡張する代わりに直接探索対象を合わせる。
    #    (BruteForceGrep / FTS5 / TFIDF は全サブディレクトリを走査するため、site-packages 等を除外した
    #     FileSystemTreeAdapter と同一ファイル集合に揃える)
    import math, re, sqlite3, time
    from collections import Counter
    from systemone_pathfinder.baselines import tokenize_text

    # 同一ファイル集合を収集（534 ファイル）
    corpus_files: List[Path] = sorted(
        p for p in stdlib_root.rglob("*.py") if not (set(p.relative_to(stdlib_root).parts) & STDLIB_SKIP_DIRS)
    )
    print(f"Corpus: {stdlib_root} ({len(corpus_files)} .py files)", flush=True)

    # 1) SQLite FTS5 構築
    t0 = time.perf_counter()
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE VIRTUAL TABLE docs USING fts5(rel_path, content)")
    fts_rows: List[Tuple[str, str]] = []
    file_texts: Dict[str, str] = {}
    for f in corpus_files:
        rel = f.relative_to(stdlib_root).as_posix()
        txt = f.read_text(encoding="utf-8", errors="replace")[:20000]
        file_texts[rel] = txt
        fts_rows.append((rel, " ".join(tokenize_text(f"{rel} {txt}"))))
    conn.executemany("INSERT INTO docs(rel_path, content) VALUES (?, ?)", fts_rows)
    conn.commit()
    fts_build_ms = (time.perf_counter() - t0) * 1000.0

    # 2) TF-IDF RAG 構築 (1000文字チャンク)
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

    # 3) System 1 Pathfinder
    adapter = FileSystemTreeAdapter(
        stdlib_root,
        skip_dirs=STDLIB_SKIP_DIRS,
        allowed_extensions=exts,
    )
    finder_no_sprt = Pathfinder(
        client=client,
        adapter=adapter,
        temperature=1.0,
        stop_threshold=0.70,
        max_expansions=8,
        max_depth=4,
        scoring_mode="normalized",
    )
    sprt = SPRTMonitor(theta0=0.20, theta1=0.75, alpha=0.05, beta=0.10, mode="beta_density", concentration=4.0)
    finder_with_sprt = Pathfinder(
        client=client,
        adapter=adapter,
        temperature=1.0,
        stop_threshold=0.70,
        max_expansions=8,
        max_depth=4,
        scoring_mode="normalized",
        sprt_monitor=sprt,
    )

    pos_records: Dict[str, List[Dict[str, Any]]] = {
        "brute_force_grep": [],
        "sqlite_fts5": [],
        "tfidf_vector_rag": [],
        "system1_pathfinder_sprt": [],
    }

    print(f"=== Running {len(POSITIVE_CASES)} Positive Queries ===", flush=True)
    for idx, (query, expected_rel) in enumerate(POSITIVE_CASES, 1):
        for name, fn, b_ms in (
            ("brute_force_grep", run_grep, 0.0),
            ("sqlite_fts5", run_fts, fts_build_ms),
            ("tfidf_vector_rag", run_tfidf, tfidf_build_ms),
        ):
            hits, s_ms = fn(query, top_k=3)
            pos_records[name].append(
                {
                    "query": query,
                    "expected": expected_rel,
                    "top1": hits[0] if hits else "NONE",
                    "r1": bool(hits and hits[0] == expected_rel),
                    "r3": expected_rel in hits,
                    "build_ms": round(b_ms, 2),
                    "search_ms": round(s_ms, 2),
                }
            )

        res = finder_with_sprt.search(query, root_id=str(stdlib_root), top_k=1)
        hit_rel = (
            Path(res.targets[0].node.node_id).relative_to(stdlib_root).as_posix()
            if res.targets
            else "NONE"
        )
        pos_records["system1_pathfinder_sprt"].append(
            {
                "query": query,
                "expected": expected_rel,
                "top1": hit_rel,
                "r1": hit_rel == expected_rel,
                "r3": hit_rel == expected_rel,
                "build_ms": 0.0,
                "search_ms": round(res.total_latency_ms, 1),
                "expansions": res.expansions,
                "leaf_checks": res.leaf_checks,
                "api_calls": res.api_calls,
                "stopped_by_sprt": res.stopped_by_sprt,
            }
        )
        print(
            f"  [{idx:2d}/{len(POSITIVE_CASES)}] exp={expected_rel:30s} -> S1={hit_rel:30s} "
            f"(calls={res.api_calls}, ms={res.total_latency_ms:.0f}, sprt={res.stopped_by_sprt})",
            flush=True,
        )

    # 4) 負例 12 問: SPRT なし vs Beta SPRT あり
    print(f"\n=== Running {len(NEGATIVE_CASES)} Negative Queries (SPRT Ablation) ===", flush=True)
    neg_no_sprt: List[Dict[str, Any]] = []
    neg_with_sprt: List[Dict[str, Any]] = []
    for idx, query in enumerate(NEGATIVE_CASES, 1):
        r0 = finder_no_sprt.search(query, root_id=str(stdlib_root), top_k=1)
        r1 = finder_with_sprt.search(query, root_id=str(stdlib_root), top_k=1)
        neg_no_sprt.append(
            {
                "query": query,
                "false_positive": len(r0.targets) > 0,
                "expansions": r0.expansions,
                "leaf_checks": r0.leaf_checks,
                "api_calls": r0.api_calls,
                "search_ms": round(r0.total_latency_ms, 1),
            }
        )
        neg_with_sprt.append(
            {
                "query": query,
                "false_positive": len(r1.targets) > 0,
                "stopped_by_sprt": r1.stopped_by_sprt,
                "expansions": r1.expansions,
                "leaf_checks": r1.leaf_checks,
                "api_calls": r1.api_calls,
                "search_ms": round(r1.total_latency_ms, 1),
            }
        )
        print(
            f"  [NEG {idx:2d}/{len(NEGATIVE_CASES)}] no_sprt_calls={r0.api_calls} ({r0.total_latency_ms:.0f}ms) "
            f"vs sprt_calls={r1.api_calls} ({r1.total_latency_ms:.0f}ms, stopped={r1.stopped_by_sprt})",
            flush=True,
        )

    # 集計と統計検定
    s1_r1_vec = [r["r1"] for r in pos_records["system1_pathfinder_sprt"]]
    s1_lat_vec = [r["search_ms"] for r in pos_records["system1_pathfinder_sprt"]]
    pos_summary: Dict[str, Any] = {}
    for name, rows in pos_records.items():
        n = len(rows)
        k1 = sum(1 for r in rows if r["r1"])
        k3 = sum(1 for r in rows if r["r3"])
        lats = [r["search_ms"] for r in rows]
        pos_summary[name] = {
            "n_queries": n,
            "recall_at_1": round(k1 / n, 3),
            "recall_at_1_ci95": [round(x, 3) for x in clopper_pearson_ci(k1, n)],
            "recall_at_3": round(k3 / n, 3),
            "recall_at_3_ci95": [round(x, 3) for x in clopper_pearson_ci(k3, n)],
            "mcnemar_vs_s1_r1_p": round(mcnemar_exact_test(s1_r1_vec, [r["r1"] for r in rows])["p_value"], 6),
            "build_ms": rows[0]["build_ms"],
            "avg_search_ms": round(sum(lats) / n, 1),
            "search_ms_ci95": [round(x, 1) for x in bootstrap_ci(lats)],
            "wilcoxon_latency_vs_s1_p": round(wilcoxon_signed_rank_test(s1_lat_vec, lats)["p_value"], 6),
            "avg_expansions": round(sum(r.get("expansions", 0) for r in rows) / n, 2),
            "avg_leaf_checks": round(sum(r.get("leaf_checks", 0) for r in rows) / n, 2),
            "avg_api_calls": round(sum(r.get("api_calls", 0) for r in rows) / n, 2),
            "false_rejection_rate_sprt": round(
                sum(1 for r in rows if r.get("stopped_by_sprt", False)) / n, 3
            ),
            "details": rows,
        }

    neg_summary = {
        "n_negative": len(NEGATIVE_CASES),
        "no_sprt_avg_calls": round(sum(r["api_calls"] for r in neg_no_sprt) / len(neg_no_sprt), 2),
        "sprt_avg_calls": round(sum(r["api_calls"] for r in neg_with_sprt) / len(neg_with_sprt), 2),
        "no_sprt_avg_ms": round(sum(r["search_ms"] for r in neg_no_sprt) / len(neg_no_sprt), 1),
        "sprt_avg_ms": round(sum(r["search_ms"] for r in neg_with_sprt) / len(neg_with_sprt), 1),
        "sprt_early_stop_rate": round(
            sum(1 for r in neg_with_sprt if r["stopped_by_sprt"]) / len(neg_with_sprt), 3
        ),
        "no_sprt_fp_rate": round(sum(1 for r in neg_no_sprt if r["false_positive"]) / len(neg_no_sprt), 3),
        "sprt_fp_rate": round(sum(1 for r in neg_with_sprt if r["false_positive"]) / len(neg_with_sprt), 3),
        "wilcoxon_calls_p": round(
            wilcoxon_signed_rank_test(
                [r["api_calls"] for r in neg_no_sprt],
                [r["api_calls"] for r in neg_with_sprt],
            )["p_value"],
            6,
        ),
        "details_no_sprt": neg_no_sprt,
        "details_with_sprt": neg_with_sprt,
    }

    out = {
        "corpus": {
            "name": "Python Standard Library (excluding site-packages/test/tkinter)",
            "total_py_files": len(corpus_files),
            "root_branching_factor": len(adapter.get_children(str(stdlib_root))),
            "total_queries": len(POSITIVE_CASES) + len(NEGATIVE_CASES),
            "positive_queries": len(POSITIVE_CASES),
            "negative_queries": len(NEGATIVE_CASES),
        },
        "positive_comparison": pos_summary,
        "negative_sprt_ablation": neg_summary,
    }

    out_path = project_root / "experiments" / "benchmark_stdlib_step2_results.json"
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nSaved Step 2 results to {out_path}", flush=True)


if __name__ == "__main__":
    main()
