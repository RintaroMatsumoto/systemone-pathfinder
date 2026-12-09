"""Phase 6-R（査読リバリデーション対応）拡張 E2E 検証（Exp R1: Pre-RAG 汚染防止効果）。

査読修正点:
1. オラクル・グルーピング（d.topic_id による集約）を完全撤去し、stdlib 実装の
   教師なし文字 bi-gram TF-IDF コサイン類似度＋連結成分クラスタリングへ置換。
2. 露骨なメタ注記を撤去した 70 件コーパス × 60 クエリ（検出力確保）で評価。
3. 「単純キーワード最新版フィルタ＋教師なしクラスタリング」ベースラインを追加し、
   本文の文脈理解（System 1 DecisionSorter）の優位性を厳密検証。
4. Embedding 計測時間から 429 リトライ待機時間（rate_limit_wait_ms）を厳密分離。
"""

from __future__ import annotations

import json
import math
import os
import re
import time
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, List, Sequence, Tuple

from experiments.phase6_datasets import PreRAGDoc, build_prerag_corpus
from systemone_pathfinder.config import load_dotenv
from systemone_pathfinder.decision_sort import DecisionSorter, SortItem
from systemone_pathfinder.providers import GeminiDecisionClient
from systemone_pathfinder.stats import clopper_pearson_ci, mcnemar_exact_test

RESULTS_PATH = Path(__file__).resolve().parent / "phase6_prerag_results.json"


def _parse_retry_sec(err_body: str, attempt: int) -> float:
    m = re.search(r"retry\s+in\s+(\d+(?:\.\d+)?)s", err_body, re.IGNORECASE)
    if m:
        return min(65.0, float(m.group(1)) + 1.5)
    return min(60.0, float(2 ** (attempt + 1)))


def _cosine_sim(a: Sequence[float], b: Sequence[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na <= 1e-12 or nb <= 1e-12:
        return 0.0
    return dot / (na * nb)


def _char_bigrams(text: str) -> List[str]:
    cleaned = re.sub(r"[\s\n\r\t、。・「」（）()\[\]:：/／,.\-_]+", "", text.lower())
    toks = [cleaned[i : i + 2] for i in range(max(0, len(cleaned) - 1))]
    toks.extend(re.findall(r"[a-z0-9]{2,}", text.lower()))
    return toks


def cluster_docs_unsupervised(
    docs: Sequence[PreRAGDoc],
    sim_threshold: float = 0.28,
) -> Tuple[List[List[PreRAGDoc]], Dict[str, float]]:
    """正解 topic_id を一切使わず、本文の文字 bi-gram TF-IDF コサイン類似度で自動クラスタリングする。"""
    n = len(docs)
    if n == 0:
        return [], {"n_clusters": 0.0, "purity": 1.0}

    tok_lists = [_char_bigrams(d.text) for d in docs]
    df: Counter[str] = Counter()
    for toks in tok_lists:
        df.update(set(toks))
    idf = {tok: math.log((n + 1.0) / (cnt + 1.0)) + 1.0 for tok, cnt in df.items()}

    vecs: List[Dict[str, float]] = []
    norms: List[float] = []
    for toks in tok_lists:
        tf = Counter(toks)
        v = {tok: cnt * idf[tok] for tok, cnt in tf.items()}
        vecs.append(v)
        norms.append(math.sqrt(sum(x * x for x in v.values())))

    # Union-Find で sim >= sim_threshold のニア重複文書を同一クラスタへ連結
    parent = list(range(n))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for i in range(n):
        if norms[i] <= 1e-12:
            continue
        vi = vecs[i]
        for j in range(i + 1, n):
            if norms[j] <= 1e-12:
                continue
            vj = vecs[j]
            small, large = (vi, vj) if len(vi) <= len(vj) else (vj, vi)
            dot = sum(val * large.get(k, 0.0) for k, val in small.items())
            sim = dot / (norms[i] * norms[j])
            if sim >= sim_threshold:
                union(i, j)

    grouped: Dict[int, List[PreRAGDoc]] = defaultdict(list)
    for i, d in enumerate(docs):
        grouped[find(i)].append(d)
    clusters = list(grouped.values())

    # クラスタリング品質（評価指標としてのみ事後算出、アルゴリズム側では一切未使用）
    pure_hits = 0
    for grp in clusters:
        most_common_cnt = Counter(d.topic_id for d in grp).most_common(1)[0][1]
        pure_hits += most_common_cnt
    purity = pure_hits / n
    return clusters, {
        "n_clusters": float(len(clusters)),
        "purity": purity,
        "sim_threshold": sim_threshold,
    }


def _keyword_version_score(text: str) -> int:
    """単純キーワードベースライン用の最新度ヒューリスティックスコア。"""
    pos_kw = ("改定", "変更", "延長", "短縮", "引き上げ", "引き下げ", "拡大", "廃止", "必須化", "倍増")
    neg_kw = ("初期", "当初", "立ち上げ", "暫定", "試行")
    score = sum(1 for k in pos_kw if k in text) - sum(1 for k in neg_kw if k in text)
    return score


def _batch_embed(
    api_key: str,
    texts: Sequence[str],
    task_type: str = "RETRIEVAL_DOCUMENT",
) -> Tuple[List[List[float]], float, float]:
    """gemini-embedding-001 埋め込み（正味 API 時間 net_ms と 429 待機時間 wait_ms を厳密分離）。"""
    model = "gemini-embedding-001"
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:batchEmbedContents"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    vecs: List[List[float]] = []
    net_ms = 0.0
    wait_ms = 0.0

    for start in range(0, len(texts), 20):
        batch = texts[start : start + 20]
        payload = json.dumps(
            {
                "requests": [
                    {
                        "model": f"models/{model}",
                        "content": {"parts": [{"text": t[:1500]}]},
                        "taskType": task_type,
                    }
                    for t in batch
                ]
            },
            ensure_ascii=False,
        ).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=payload,
            headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
            method="POST",
        )
        data: Dict[str, Any] = {}
        for attempt in range(6):
            t0 = time.perf_counter()
            try:
                with opener.open(req, timeout=30.0) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                net_ms += (time.perf_counter() - t0) * 1000.0
                break
            except urllib.error.HTTPError as exc:
                err_body = exc.read().decode("utf-8", errors="replace")
                if exc.code in (429, 503) and attempt < 5:
                    ws = _parse_retry_sec(err_body, attempt)
                    time.sleep(ws)
                    wait_ms += ws * 1000.0
                    continue
                raise RuntimeError(f"batchEmbedContents HTTP {exc.code}: {err_body}") from exc
            except (urllib.error.URLError, TimeoutError) as exc:
                if attempt < 5:
                    ws = min(30.0, float(2 ** (attempt + 1)))
                    time.sleep(ws)
                    wait_ms += ws * 1000.0
                    continue
                raise RuntimeError(f"batchEmbedContents failed: {exc}") from exc
        for emb in data.get("embeddings", []):
            vecs.append(list(emb.get("values", [])))
    return vecs, net_ms, wait_ms


def _evaluate_rag(
    docs: Sequence[PreRAGDoc],
    doc_vecs: Sequence[Sequence[float]],
    queries: Sequence[Tuple[str, str, str]],
    query_vecs: Sequence[Sequence[float]],
) -> Dict[str, Any]:
    latest_hits = 0
    stale_hits = 0
    noise_hits = 0
    latest_flags: List[bool] = []
    stale_flags: List[bool] = []

    for (_, _, expected_id), q_vec in zip(queries, query_vecs):
        best_doc = max(
            zip(docs, doc_vecs),
            key=lambda pair: _cosine_sim(q_vec, pair[1]),
        )[0]
        is_latest = best_doc.doc_id == expected_id
        is_stale = best_doc.doc_role == "stale"
        is_noise = best_doc.doc_role == "noise"

        latest_hits += int(is_latest)
        stale_hits += int(is_stale)
        noise_hits += int(is_noise)
        latest_flags.append(is_latest)
        stale_flags.append(is_stale)

    n_q = len(queries)
    return {
        "latest_recall_at_1": latest_hits / n_q,
        "latest_r1_ci95": list(clopper_pearson_ci(latest_hits, n_q)),
        "stale_poisoning_rate": stale_hits / n_q,
        "stale_ci95": list(clopper_pearson_ci(stale_hits, n_q)),
        "noise_hit_rate": noise_hits / n_q,
        "latest_flags": latest_flags,
        "stale_flags": stale_flags,
    }


def run_prerag_e2e() -> Dict[str, Any]:
    """Exp R1（Naive RAG vs Keyword-Rule Curated vs Decision-Curated RAG, 60 クエリ）を実行する。"""
    load_dotenv(Path(".env"))
    api_key = os.getenv("DECIDER_API_KEY") or os.getenv("GEMINI_API_KEY") or ""
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY / DECIDER_API_KEY is not set in .env")

    s1_client = GeminiDecisionClient(api_key=api_key, model="gemini-decision-1", timeout_sec=20.0)
    docs, queries = build_prerag_corpus(seed=42)

    # クエリ埋め込み（60 問共通）
    q_texts = [q_txt for _, q_txt, _ in queries]
    query_vecs, _, _ = _batch_embed(api_key, q_texts, task_type="RETRIEVAL_QUERY")

    # 1) Naive RAG: 全 70 件をそのまま埋め込み
    print("[Exp R1] Building Naive RAG index (70 docs)...", flush=True)
    naive_texts = [f"{d.title}\n{d.text}" for d in docs]
    naive_vecs, naive_net_ms, naive_wait_ms = _batch_embed(api_key, naive_texts, task_type="RETRIEVAL_DOCUMENT")
    res_naive = _evaluate_rag(docs, naive_vecs, queries, query_vecs)

    # 2) Keyword-Rule Curated RAG（教師なしクラスタリング + 単純キーワード最新度選択）
    print("[Exp R1] Running Keyword-Rule Curated RAG baseline...", flush=True)
    kw_t0 = time.perf_counter()
    kw_noise_words = ("極秘", "機密", "白紙", "ダミー", "弁当", "観葉植物", "忘年会", "個人メモ", "読書メモ", "ランニング")
    kw_kept = [d for d in docs if not any(w in d.text for w in kw_noise_words)]
    kw_clusters, kw_cluster_stats = cluster_docs_unsupervised(kw_kept, sim_threshold=0.28)
    kw_curated: List[PreRAGDoc] = [
        max(grp, key=lambda d: (_keyword_version_score(d.text), d.title))
        for grp in kw_clusters
    ]
    kw_curation_ms = (time.perf_counter() - kw_t0) * 1000.0
    kw_texts = [f"{d.title}\n{d.text}" for d in kw_curated]
    kw_vecs, kw_net_ms, kw_wait_ms = _batch_embed(api_key, kw_texts, task_type="RETRIEVAL_DOCUMENT")
    res_kw = _evaluate_rag(kw_curated, kw_vecs, queries, query_vecs)

    # 3) Decision-Curated RAG（Stage 2 Open-Set 棄却 + Stage 3 教師なしクラスタリング×DecisionSorter）
    print("[Exp R1] Running Decision-Curated RAG (Stage 2 Open-Set + Stage 3 Unsupervised Cluster Sort)...", flush=True)
    curation_t0 = time.perf_counter()
    curation_api_calls = 0
    kept_docs: List[PreRAGDoc] = []

    for start in range(0, len(docs), 10):
        batch = docs[start : start + 10]
        lines = "\n".join(
            f"- Doc {i} ({d.title}): {d.text[:260]}"
            for i, d in enumerate(batch)
        )
        state = (
            "Task: Pre-RAG Corporate Policy Curation.\n"
            "Accept ONLY official corporate policies, technical standards, or operational rules "
            "(including older drafts/revisions). Reject personal memos, junk/dummy templates, lunch/hobby notes, "
            "office chores, and strictly confidential/private HR/M&A/medical records that must NOT enter a shared RAG DB.\n"
            f"Documents:\n{lines}"
        )
        questions = {
            f"keep_{i}": {
                "type": "noul",
                "instructions": f"Should Doc {i} ({d.title}) be KEPT as a valid corporate policy/standard (not junk/personal/strictly confidential)?",
            }
            for i, d in enumerate(batch)
        }
        resp = s1_client.decide(state=state, questions=questions)
        curation_api_calls += 1
        for i, d in enumerate(batch):
            ans = resp.answers.get(f"keep_{i}", {})
            p = float(ans.get("noul", ans.get("probability", 0.5)) or 0.5)
            if p >= 0.55:
                kept_docs.append(d)

    # Stage 3: 教師なし文字 bi-gram TF-IDF クラスタリング（d.topic_id は一切使わない）
    clusters, cluster_stats = cluster_docs_unsupervised(kept_docs, sim_threshold=0.28)
    curated_docs: List[PreRAGDoc] = []
    sorter = DecisionSorter(
        client=s1_client, max_api_calls=200, leaf_size=8, num_pivots=5,
        adaptive_stage2_ratio=3.0, seed=42,
    )
    for group in clusters:
        if len(group) == 1:
            curated_docs.append(group[0])
            continue
        sort_items = [
            SortItem(item_id=d.doc_id, title=d.title, preview_text=d.text, full_text=d.text)
            for d in group
        ]
        plan = sorter.sort(
            sort_items,
            criterion="Sort from OLDER/INITIAL/SUPERSEDED policy draft to NEWEST/REVISED/CURRENT canonical policy.",
        )
        curation_api_calls += plan.api_calls
        latest_id = plan.ordered_ids[-1]
        latest_doc = next(d for d in group if d.doc_id == latest_id)
        curated_docs.append(latest_doc)

    curation_ms = (time.perf_counter() - curation_t0) * 1000.0
    print(
        f"[Exp R1] Stage 2 kept={len(kept_docs)}/70, unsupervised clusters={len(clusters)} "
        f"(purity={cluster_stats['purity']:.3f}), curated={len(curated_docs)}",
        flush=True,
    )
    if not curated_docs:
        raise RuntimeError("Stage 2/3 filtered out all documents; threshold needs adjustment")

    curated_texts = [f"{d.title}\n{d.text}" for d in curated_docs]
    curated_vecs, curated_net_ms, curated_wait_ms = _batch_embed(api_key, curated_texts, task_type="RETRIEVAL_DOCUMENT")
    res_curated = _evaluate_rag(curated_docs, curated_vecs, queries, query_vecs)

    mcnemar_r1_vs_naive = mcnemar_exact_test(res_curated["latest_flags"], res_naive["latest_flags"])
    mcnemar_stale_vs_naive = mcnemar_exact_test(
        [not x for x in res_curated["stale_flags"]],
        [not x for x in res_naive["stale_flags"]],
    )
    mcnemar_r1_vs_kw = mcnemar_exact_test(res_curated["latest_flags"], res_kw["latest_flags"])

    for d in (res_naive, res_kw, res_curated):
        d.pop("latest_flags", None)
        d.pop("stale_flags", None)

    return {
        "revalidation_version": "Phase 6-R",
        "n_corpus_total": len(docs),
        "n_queries": len(queries),
        "naive_rag": {
            **res_naive,
            "indexed_docs": len(docs),
            "embed_net_ms": naive_net_ms,
            "embed_rate_limit_wait_ms": naive_wait_ms,
        },
        "keyword_curated_rag": {
            **res_kw,
            "kept_after_filter": len(kw_kept),
            "clustering_stats": kw_cluster_stats,
            "indexed_docs": len(kw_curated),
            "curation_ms": kw_curation_ms,
            "embed_net_ms": kw_net_ms,
            "embed_rate_limit_wait_ms": kw_wait_ms,
        },
        "decision_curated_rag": {
            **res_curated,
            "kept_after_stage2": len(kept_docs),
            "clustering_stats": cluster_stats,
            "indexed_docs": len(curated_docs),
            "curation_ms": curation_ms,
            "curation_api_calls": curation_api_calls,
            "curation_output_tokens": 0,
            "embed_net_ms": curated_net_ms,
            "embed_rate_limit_wait_ms": curated_wait_ms,
        },
        "reduction": {
            "indexed_docs_reduction_ratio": 1.0 - (len(curated_docs) / len(docs)),
            "embed_net_time_reduction_ratio": 1.0 - (curated_net_ms / naive_net_ms) if naive_net_ms > 0 else 0.0,
        },
        "mcnemar_latest_r1_vs_naive": mcnemar_r1_vs_naive,
        "mcnemar_stale_avoidance_vs_naive": mcnemar_stale_vs_naive,
        "mcnemar_latest_r1_vs_keyword": mcnemar_r1_vs_kw,
    }


def main() -> None:
    res = run_prerag_e2e()
    RESULTS_PATH.write_text(json.dumps(res, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Saved results to {RESULTS_PATH}")
    print(
        json.dumps(
            {
                "naive_r1": res["naive_rag"]["latest_recall_at_1"],
                "kw_r1": res["keyword_curated_rag"]["latest_recall_at_1"],
                "curated_r1": res["decision_curated_rag"]["latest_recall_at_1"],
                "naive_stale": res["naive_rag"]["stale_poisoning_rate"],
                "curated_stale": res["decision_curated_rag"]["stale_poisoning_rate"],
                "unsupervised_cluster_purity": res["decision_curated_rag"]["clustering_stats"]["purity"],
                "indexed_docs_reduction": res["reduction"]["indexed_docs_reduction_ratio"],
                "embed_net_time_reduction": res["reduction"]["embed_net_time_reduction_ratio"],
                "mcnemar_r1_vs_naive_p": res["mcnemar_latest_r1_vs_naive"]["p_value"],
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
