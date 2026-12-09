"""Phase 6-R（査読リバリデーション対応）Track B/C 実機ベンチマーク（Exp F1〜F2, A1）。

査読修正点:
1. Exp F1 の言語統一（日本語フォルダ seed × 日本語対象文書）＋日本語対応文字 bi-gram TF-IDF
   キーワードベースラインへ公平強化。
2. _run_llm_summary_filing に ProxyHandler({})・堅牢 429 リトライ・柔軟パス正規化パーサを導入し、
   パス表記揺れによる不当な NONE 落ちを排除（parse_failures も明示記録）。
3. Exp A1 の疑似反復（同一 4 問の 5 回コピー）および KV 構造化表記を完全撤去し、
   非構造化ビジネス文書プールからの独立 20 試行（4 基準 × 5 異なるシード）へ刷新。
4. Exp A1 後段ソートをリーク除去済み Task T2 で「無指定」「特定基準のみ」「特定基準＋簡潔アンカー」
   の 3 条件比較へ拡充。
"""

from __future__ import annotations

import argparse
import json
import math
import os
import random
import re
import tempfile
import time
import urllib.error
import urllib.request
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Sequence, Tuple

from experiments.phase6_datasets import (
    build_criterion_hypotheses,
    build_filing_filesystem_dataset,
    build_independent_elicitation_trial,
    build_task_t2_dataset,
)
from systemone_pathfinder.client import DecisionClient, SystemOneHttpClient, SystemOneResponse
from systemone_pathfinder.config import load_dotenv
from systemone_pathfinder.criterion_elicitor import CriterionElicitor
from systemone_pathfinder.decision_filing import DecisionFiler, FolderTreeAdapter
from systemone_pathfinder.decision_sort import DecisionSorter, SortItem, kendall_tau
from systemone_pathfinder.providers import GeminiDecisionClient
from systemone_pathfinder.stats import clopper_pearson_ci, mcnemar_exact_test

RESULTS_PATH = Path(__file__).resolve().parent / "phase6_filing_results.json"


class _PacedClient:
    """QPS 上限回避用の最小間隔ペーシングラッパー。"""

    def __init__(self, inner: DecisionClient, min_interval_sec: float = 0.45) -> None:
        self._inner = inner
        self._min_interval = min_interval_sec
        self._last_ts = 0.0

    def decide(self, state: str, questions: Dict[str, Dict[str, Any]]) -> SystemOneResponse:
        now = time.monotonic()
        wait = self._min_interval - (now - self._last_ts)
        if wait > 0:
            time.sleep(wait)
        resp = self._inner.decide(state=state, questions=questions)
        self._last_ts = time.monotonic()
        return resp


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


def _char_bigram_tokens(text: str) -> List[str]:
    """日本語・英語両対応の文字 bi-gram＋英数字単語トークナイザ（stdlib のみ）。"""
    cleaned = re.sub(r"[\s\n\r\t、。・「」（）()\[\]:：/／,.\-_]+", "", text.lower())
    tokens: List[str] = []
    if len(cleaned) >= 2:
        tokens.extend(cleaned[i : i + 2] for i in range(len(cleaned) - 1))
    words = re.findall(r"[a-z0-9]{2,}", text.lower())
    tokens.extend(words)
    return tokens


def _tfidf_cosine_sparse(a: Dict[str, float], b: Dict[str, float]) -> float:
    if not a or not b:
        return 0.0
    if len(a) > len(b):
        a, b = b, a
    dot = sum(v * b.get(k, 0.0) for k, v in a.items())
    na = math.sqrt(sum(v * v for v in a.values()))
    nb = math.sqrt(sum(v * v for v in b.values()))
    if na <= 1e-12 or nb <= 1e-12:
        return 0.0
    return dot / (na * nb)


def _batch_embed(
    api_key: str,
    texts: Sequence[str],
    task_type: str = "RETRIEVAL_DOCUMENT",
) -> Tuple[List[List[float]], float, float]:
    """gemini-embedding-001 でテキスト群をバッチ埋め込みする（net_ms と rate_limit_wait_ms を分離）。"""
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


def _run_keyword_tfidf_baseline(
    items: Sequence[SortItem],
    leaf_summaries: Dict[str, str],
    id_truth: Dict[str, str],
    threshold: float = 0.08,
) -> Dict[str, Any]:
    """日本語・英語対応の文字 bi-gram TF-IDF ベースライン（公平比較版）。"""
    t_build0 = time.perf_counter()
    leaf_ids = list(leaf_summaries.keys())
    leaf_tok_lists = [_char_bigram_tokens(leaf_summaries[fid]) for fid in leaf_ids]
    df: Counter[str] = Counter()
    for toks in leaf_tok_lists:
        df.update(set(toks))
    n_docs = len(leaf_ids)
    idf = {tok: math.log((n_docs + 1.0) / (cnt + 1.0)) + 1.0 for tok, cnt in df.items()}

    def _vec(toks: Sequence[str]) -> Dict[str, float]:
        tf = Counter(toks)
        return {tok: (cnt * idf.get(tok, 1.0)) for tok, cnt in tf.items()}

    leaf_vecs = [_vec(toks) for toks in leaf_tok_lists]
    build_ms = (time.perf_counter() - t_build0) * 1000.0

    t_q0 = time.perf_counter()
    id_correct = 0
    ood_rejected = 0
    ood_fa = 0
    id_flags: List[bool] = []
    n_id = sum(1 for it in items if it.item_id in id_truth)
    n_ood = len(items) - n_id

    for it in items:
        q_vec = _vec(_char_bigram_tokens(it.preview_text))
        sims = [(_tfidf_cosine_sparse(q_vec, lv), fid) for lv, fid in zip(leaf_vecs, leaf_ids)]
        best_sim, best_fid = max(sims, key=lambda x: x[0])
        is_assign = best_sim >= threshold
        if it.item_id in id_truth:
            ok = is_assign and best_fid == id_truth[it.item_id]
            id_correct += int(ok)
            id_flags.append(ok)
        else:
            if not is_assign:
                ood_rejected += 1
            else:
                ood_fa += 1
    query_ms = (time.perf_counter() - t_q0) * 1000.0
    return {
        "id_accuracy": id_correct / max(1, n_id),
        "id_ci95": list(clopper_pearson_ci(id_correct, max(1, n_id))),
        "ood_recall": ood_rejected / max(1, n_ood),
        "ood_false_assignment_rate": ood_fa / max(1, n_ood),
        "build_ms": build_ms,
        "per_item_ms": query_ms / max(1, len(items)),
        "total_output_tokens": 0,
        "id_flags": id_flags,
    }


def _run_embedding_centroid_baseline(
    api_key: str,
    items: Sequence[SortItem],
    leaf_summaries: Dict[str, str],
    id_truth: Dict[str, str],
    threshold: float = 0.68,
) -> Dict[str, Any]:
    leaf_ids = list(leaf_summaries.keys())
    leaf_texts = [leaf_summaries[fid] for fid in leaf_ids]
    centroid_vecs, build_ms, build_wait_ms = _batch_embed(api_key, leaf_texts, task_type="RETRIEVAL_DOCUMENT")

    item_texts = [f"{it.title}\n{it.preview_text}" for it in items]
    item_vecs, query_ms, query_wait_ms = _batch_embed(api_key, item_texts, task_type="RETRIEVAL_QUERY")

    id_correct = 0
    ood_rejected = 0
    ood_fa = 0
    id_flags: List[bool] = []
    ood_flags: List[bool] = []
    n_id = sum(1 for it in items if it.item_id in id_truth)
    n_ood = len(items) - n_id

    for it, vec in zip(items, item_vecs):
        sims = [(_cosine_sim(vec, c_vec), fid) for c_vec, fid in zip(centroid_vecs, leaf_ids)]
        best_sim, best_fid = max(sims, key=lambda x: x[0])
        is_assign = best_sim >= threshold
        if it.item_id in id_truth:
            ok = is_assign and best_fid == id_truth[it.item_id]
            id_correct += int(ok)
            id_flags.append(ok)
        else:
            if not is_assign:
                ood_rejected += 1
                ood_flags.append(True)
            else:
                ood_fa += 1
                ood_flags.append(False)

    return {
        "id_accuracy": id_correct / max(1, n_id),
        "id_ci95": list(clopper_pearson_ci(id_correct, max(1, n_id))),
        "ood_recall": ood_rejected / max(1, n_ood),
        "ood_false_assignment_rate": ood_fa / max(1, n_ood),
        "build_ms": build_ms,
        "per_item_ms": query_ms / max(1, len(items)),
        "rate_limit_wait_ms": build_wait_ms + query_wait_ms,
        "total_output_tokens": 0,
        "id_flags": id_flags,
        "ood_flags": ood_flags,
    }


def _resolve_folder_prediction(raw_folder_id: str, rel_to_abs: Dict[str, str]) -> str:
    """汎用 LLM 出力の表記揺れ（先頭/末尾スラッシュ、ルート名付与、大文字小文字）を柔軟に正規化する。"""
    cand = raw_folder_id.strip().strip("\"'`").replace("\\", "/").strip("/")
    if not cand or cand.upper() == "NONE":
        return ""
    if cand in rel_to_abs:
        return rel_to_abs[cand]
    lower_map = {k.lower(): v for k, v in rel_to_abs.items()}
    cand_low = cand.lower()
    if cand_low in lower_map:
        return lower_map[cand_low]
    # company_workspace/engineering/auth のようなルート接頭辞付きに対応
    for rel_low, abs_path in lower_map.items():
        if cand_low.endswith("/" + rel_low) or cand_low == rel_low:
            return abs_path
    # 葉フォルダ名（例: "auth"）のみ返した場合の一意マッチ
    leaf_matches = [abs_path for rel_low, abs_path in lower_map.items() if rel_low.split("/")[-1] == cand_low]
    if len(leaf_matches) == 1:
        return leaf_matches[0]
    return ""


def _run_llm_summary_filing(
    api_key: str,
    items: Sequence[SortItem],
    leaf_summaries: Dict[str, str],
    id_truth: Dict[str, str],
    root_path: Path,
    model: str = "gemini-3.5-flash-lite",
) -> Dict[str, Any]:
    """llama-fs 型：汎用 LLM でファイル要約生成＋フォルダ JSON 判定（公平パーサ＋堅牢リトライ版）。"""
    use_vertex = os.getenv("USE_VERTEX_LLM", "").strip() == "1"
    vertex_proj = os.getenv("VERTEX_PROJECT_ID", "").strip()
    if use_vertex and vertex_proj:
        import subprocess
        token = subprocess.check_output(
            ["gcloud", "auth", "application-default", "print-access-token"],
            shell=True,
            text=True,
        ).strip()
        url = (
            f"https://aiplatform.googleapis.com/v1/projects/{vertex_proj}"
            f"/locations/global/publishers/google/models/{model}:generateContent"
        )
        headers = {"Content-Type": "application/json", "Authorization": f"Bearer {token}"}
    else:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        headers = {"Content-Type": "application/json", "x-goog-api-key": api_key}
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    rel_to_abs = {
        Path(fid).relative_to(root_path).as_posix(): fid
        for fid in leaf_summaries
    }
    folder_list_text = "\n".join(
        f'- "{rel_id}": {leaf_summaries[abs_id][:160]}'
        for rel_id, abs_id in rel_to_abs.items()
    )
    id_correct = 0
    ood_rejected = 0
    ood_fa = 0
    parse_failures = 0
    id_flags: List[bool] = []
    ood_flags: List[bool] = []
    n_id = sum(1 for it in items if it.item_id in id_truth)
    n_ood = len(items) - n_id
    net_ms = 0.0
    wait_ms = 0.0
    out_tok = 0

    for it in items:
        prompt = (
            "Summarize the document in one short sentence and classify it into ONE exact folder_id from the list below, "
            "or return 'NONE' if it is personal, junk, blank template, or strictly confidential/off-topic.\n"
            f"Folders:\n{folder_list_text}\n\n"
            f"File ({it.title}): {it.preview_text}\n\n"
            'Return ONLY JSON: {"summary": "...", "folder_id": "<exact folder_id or NONE>"}'
        )
        payload = json.dumps(
            {
                "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": {"temperature": 0.0, "responseMimeType": "application/json"},
            },
            ensure_ascii=False,
        ).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=payload,
            headers=headers,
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
                raise RuntimeError(f"llm_summary_filing HTTP {exc.code}: {err_body}") from exc
            except (urllib.error.URLError, TimeoutError):
                if attempt < 5:
                    ws = min(30.0, float(2 ** (attempt + 1)))
                    time.sleep(ws)
                    wait_ms += ws * 1000.0
                    continue
                parse_failures += 1

        usage = data.get("usageMetadata", {})
        out_tok += int(usage.get("candidatesTokenCount", 0) or 0)

        raw = ""
        cands = data.get("candidates", [])
        if cands:
            parts = cands[0].get("content", {}).get("parts", [])
            raw = "".join(str(p.get("text", "")) for p in parts if isinstance(p, dict))

        pred_rel = "NONE"
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                pred_rel = str(parsed.get("folder_id", "NONE"))
        except json.JSONDecodeError:
            m = re.search(r'"folder_id"\s*:\s*"([^"]+)"', raw)
            if m:
                pred_rel = m.group(1)
            else:
                parse_failures += 1

        pred = _resolve_folder_prediction(pred_rel, rel_to_abs)
        is_assign = bool(pred)
        if it.item_id in id_truth:
            ok = is_assign and pred == id_truth[it.item_id]
            id_correct += int(ok)
            id_flags.append(ok)
        else:
            if not is_assign:
                ood_rejected += 1
                ood_flags.append(True)
            else:
                ood_fa += 1
                ood_flags.append(False)

    return {
        "id_accuracy": id_correct / max(1, n_id),
        "id_ci95": list(clopper_pearson_ci(id_correct, max(1, n_id))),
        "ood_recall": ood_rejected / max(1, n_ood),
        "ood_false_assignment_rate": ood_fa / max(1, n_ood),
        "build_ms": 0.0,
        "per_item_ms": net_ms / max(1, len(items)),
        "rate_limit_wait_ms": wait_ms,
        "parse_failures": parse_failures,
        "total_output_tokens": out_tok,
        "id_flags": id_flags,
        "ood_flags": ood_flags,
    }


def _eval_filer_plan(plan, items: Sequence[SortItem], id_truth: Dict[str, str]) -> Dict[str, Any]:
    id_correct = 0
    ood_rejected = 0
    ood_fa = 0
    id_flags: List[bool] = []
    ood_flags: List[bool] = []
    n_id = sum(1 for it in items if it.item_id in id_truth)
    n_ood = len(items) - n_id

    for act in plan.actions:
        if act.source_id in id_truth:
            ok = act.decision == "assign" and act.target_folder_id == id_truth[act.source_id]
            id_correct += int(ok)
            id_flags.append(ok)
        else:
            if act.decision == "reject_open_set":
                ood_rejected += 1
                ood_flags.append(True)
            else:
                ood_flags.append(False)
                if act.decision == "assign":
                    ood_fa += 1

    return {
        "id_accuracy": id_correct / max(1, n_id),
        "id_ci95": list(clopper_pearson_ci(id_correct, max(1, n_id))),
        "ood_recall": ood_rejected / max(1, n_ood),
        "ood_false_assignment_rate": ood_fa / max(1, n_ood),
        "build_ms": 0.0,
        "per_item_ms": plan.total_latency_ms / max(1, len(items)),
        "api_calls": plan.api_calls,
        "total_output_tokens": plan.total_output_tokens,
        "id_flags": id_flags,
        "ood_flags": ood_flags,
    }


def run_benchmark(dry_run: bool = False) -> Dict[str, Any]:
    """Exp F1〜F2 および Exp A1（非構造化独立 20 試行）を実行する。"""
    load_dotenv(Path(".env"))
    api_key = os.getenv("DECIDER_API_KEY") or os.getenv("GEMINI_API_KEY") or ""
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY / DECIDER_API_KEY is not set in .env")

    local_s1 = SystemOneHttpClient(endpoint="http://127.0.0.1:8001", model="strands-decider-e2b", timeout_sec=2.0)
    local_ok = local_s1.health_check()
    raw_s1_client = GeminiDecisionClient(api_key=api_key, model="gemini-decision-1", timeout_sec=20.0)
    s1_client = _PacedClient(raw_s1_client, min_interval_sec=0.40)

    with tempfile.TemporaryDirectory() as tmpdir:
        root_path, id_items, id_truth, ood_items, sim_pairs = build_filing_filesystem_dataset(
            Path(tmpdir), seed=42
        )
        if dry_run:
            id_items = id_items[:5]
            ood_items = ood_items[:3]
            sim_pairs = sim_pairs[:2]

        all_f1_items = list(id_items) + list(ood_items)
        random.Random(42).shuffle(all_f1_items)

        adapter_a = FolderTreeAdapter.from_filesystem(root_path, view_mode="view_a_name_only")
        adapter_b = FolderTreeAdapter.from_filesystem(root_path, view_mode="view_b_folder_summary")

        leaf_summaries: Dict[str, str] = {}
        for cat_node in adapter_b.get_children(str(root_path)):
            for sub_node in adapter_b.get_children(cat_node.node_id):
                leaf_summaries[sub_node.node_id] = sub_node.summary

        # ------------------------------------------------------------------
        # Exp F1: 5 手法公平比較 + 損益分岐点 N*
        # ------------------------------------------------------------------
        print(f"[Exp F1] Running Keyword-TFIDF / Embedding / LLM / S1 View A & View B (N={len(all_f1_items)})...", flush=True)
        res_kw = _run_keyword_tfidf_baseline(all_f1_items, leaf_summaries, id_truth)
        res_emb = _run_embedding_centroid_baseline(api_key, all_f1_items, leaf_summaries, id_truth)
        res_llm = _run_llm_summary_filing(api_key, all_f1_items, leaf_summaries, id_truth, root_path=root_path)

        filer_a = DecisionFiler(s1_client, adapter_a, top_m=3, tau_accept=0.60, tau_reject=0.40, max_api_calls=1500)
        plan_a = filer_a.file_items(all_f1_items, root_id=str(root_path), criterion="Organize corporate documents by department and topic")
        res_s1_a = _eval_filer_plan(plan_a, all_f1_items, id_truth)

        filer_b = DecisionFiler(s1_client, adapter_b, top_m=3, tau_accept=0.60, tau_reject=0.40, max_api_calls=1500)
        plan_b = filer_b.file_items(all_f1_items, root_id=str(root_path), criterion="Organize corporate documents by department and topic")
        res_s1_b = _eval_filer_plan(plan_b, all_f1_items, id_truth)

        mcnemar_b_vs_a = mcnemar_exact_test(res_s1_b["id_flags"], res_s1_a["id_flags"])
        mcnemar_b_vs_emb_id = mcnemar_exact_test(res_s1_b["id_flags"], res_emb["id_flags"])
        mcnemar_b_vs_emb_ood = mcnemar_exact_test(res_s1_b["ood_flags"], res_emb["ood_flags"])
        mcnemar_b_vs_kw_id = mcnemar_exact_test(res_s1_b["id_flags"], res_kw["id_flags"])
        mcnemar_b_vs_llm_id = mcnemar_exact_test(res_s1_b["id_flags"], res_llm["id_flags"])

        for d in (res_kw, res_emb, res_llm, res_s1_a, res_s1_b):
            d.pop("id_flags", None)
            d.pop("ood_flags", None)

        lat_diff = res_s1_b["per_item_ms"] - res_emb["per_item_ms"]
        n_star_vs_emb = (res_emb["build_ms"] - res_s1_b["build_ms"]) / lat_diff if lat_diff > 0 else float("inf")

        # ------------------------------------------------------------------
        # Exp F2: 連続仕訳一貫性（dynamic_view_update=False vs True）
        # ------------------------------------------------------------------
        print(f"[Exp F2] Running Consistency Experiment ({len(sim_pairs)} pairs)...", flush=True)
        flat_sim_items = [it for pair in sim_pairs for it in pair]
        adapter_f2_off = FolderTreeAdapter.from_filesystem(root_path, view_mode="view_b_folder_summary")
        adapter_f2_on = FolderTreeAdapter.from_filesystem(root_path, view_mode="view_b_folder_summary")

        filer_off = DecisionFiler(s1_client, adapter_f2_off, top_m=3, tau_accept=0.60, tau_reject=0.40, dynamic_view_update=False, max_api_calls=800)
        filer_on = DecisionFiler(s1_client, adapter_f2_on, top_m=3, tau_accept=0.60, tau_reject=0.40, dynamic_view_update=True, max_api_calls=800)

        plan_off = filer_off.file_items(flat_sim_items, root_id=str(root_path), criterion="Organize borderline corporate documents")
        plan_on = filer_on.file_items(flat_sim_items, root_id=str(root_path), criterion="Organize borderline corporate documents")

        def _pair_consistency(plan) -> List[bool]:
            act_map = {a.source_id: a for a in plan.actions}
            flags: List[bool] = []
            for a_it, b_it in sim_pairs:
                aa = act_map[a_it.item_id]
                ab = act_map[b_it.item_id]
                same = (aa.decision == ab.decision) and (aa.target_folder_id == ab.target_folder_id)
                flags.append(same)
            return flags

        flags_off = _pair_consistency(plan_off)
        flags_on = _pair_consistency(plan_on)

    # ------------------------------------------------------------------
    # Exp A1: 非構造化文書ペアによる独立 20 試行（4 択 × 5 独立シード）
    # ------------------------------------------------------------------
    print("[Exp A1] Running Unstructured Independent Criterion Elicitation (4x5=20 independent trials)...", flush=True)
    hyps, sample_ex = build_criterion_hypotheses()

    n_trials_per_hyp = 1 if dry_run else 5
    a1_trials: List[Dict[str, Any]] = []
    within_3_correct = 0
    total_a1 = 0
    last_dep_el = None

    for h_idx, hyp in enumerate(hyps):
        for t_idx in range(n_trials_per_hyp):
            trial_seed = 1000 + h_idx * 100 + t_idx * 17
            q_list, truth_tbl = build_independent_elicitation_trial(trial_seed=trial_seed, n_pairs=8)

            def _make_oracle(tbl: Dict[str, Dict[str, bool]], target_id: str):
                return lambda q: tbl[q][target_id]

            # 試行ごとに新規インスタンスを生成し、完全に独立したセッションとして評価
            elicitor = CriterionElicitor(client=s1_client, stop_confidence=0.80, max_api_calls=60)
            el_res = elicitor.elicit(
                hypotheses=hyps,
                items=sample_ex,
                oracle_fn=_make_oracle(truth_tbl, hyp.hyp_id),
                candidate_questions=q_list,
                max_questions=3,
            )
            if hyp.hyp_id == "dependency":
                last_dep_el = el_res
            ok = el_res.identified_hypothesis.hyp_id == hyp.hyp_id and el_res.akinator_result.questions_asked <= 3
            within_3_correct += int(ok)
            total_a1 += 1
            a1_trials.append({
                "true_hyp": hyp.hyp_id,
                "trial": t_idx,
                "trial_seed": trial_seed,
                "pred_hyp": el_res.identified_hypothesis.hyp_id,
                "questions_asked": el_res.akinator_result.questions_asked,
                "confidence": el_res.akinator_result.confidence,
                "within_3_correct": ok,
            })

    # 後段ソート効果（リーク除去済み Task T2 の 12 件サブセットで 3 条件比較）
    t2_all, t2_true_all = build_task_t2_dataset(seed=42)
    t2_sub_ids = set(t2_true_all[: (5 if dry_run else 12)])
    t2_sub = [it for it in t2_all if it.item_id in t2_sub_ids]
    t2_sub_true = [tid for tid in t2_true_all if tid in t2_sub_ids]

    assert last_dep_el is not None
    sorter_unspec = DecisionSorter(s1_client, max_api_calls=120, leaf_size=8, num_pivots=5, adaptive_stage2_ratio=3.0, seed=42)
    plan_unspec = sorter_unspec.sort(t2_sub, criterion="Sort these documents.")

    sorter_crit_only = DecisionSorter(s1_client, max_api_calls=120, leaf_size=8, num_pivots=5, adaptive_stage2_ratio=3.0, seed=42)
    plan_crit_only = sorter_crit_only.sort(t2_sub, criterion=last_dep_el.identified_hypothesis.description)

    sorter_with_anchors = DecisionSorter(s1_client, max_api_calls=120, leaf_size=8, num_pivots=5, adaptive_stage2_ratio=3.0, seed=42)
    plan_with_anchors = sorter_with_anchors.sort(
        t2_sub,
        criterion=last_dep_el.identified_hypothesis.description,
        anchor_examples=last_dep_el.anchor_examples[:2],
    )

    tau_unspec = kendall_tau(t2_sub_true, plan_unspec.ordered_ids)
    tau_crit_only = kendall_tau(t2_sub_true, plan_crit_only.ordered_ids)
    tau_with_anchors = kendall_tau(t2_sub_true, plan_with_anchors.ordered_ids)

    return {
        "revalidation_version": "Phase 6-R",
        "dry_run": dry_run,
        "environment": {
            "cloud_system1_model": "gemini-decision-1",
            "llm_baseline_model": "gemini-3.5-flash-lite",
            "embedding_model": "gemini-embedding-001",
            "local_strands_decider_e2b": "connected" if local_ok else "unreachable (http://127.0.0.1:8001/health timed out; omitted without placeholder values)",
        },
        "exp_f1": {
            "n_id": len(id_items),
            "n_ood": len(ood_items),
            "keyword_tfidf": res_kw,
            "embedding_centroid_knn": res_emb,
            "llm_summary_json": res_llm,
            "system1_view_a": res_s1_a,
            "system1_view_b": res_s1_b,
            "mcnemar_view_b_vs_a": mcnemar_b_vs_a,
            "mcnemar_view_b_vs_emb_id": mcnemar_b_vs_emb_id,
            "mcnemar_view_b_vs_emb_ood": mcnemar_b_vs_emb_ood,
            "mcnemar_view_b_vs_kw_id": mcnemar_b_vs_kw_id,
            "mcnemar_view_b_vs_llm_id": mcnemar_b_vs_llm_id,
            "break_even_n_star_vs_embedding": n_star_vs_emb,
        },
        "exp_f2": {
            "n_pairs": len(sim_pairs),
            "dynamic_update_false_rate": sum(flags_off) / len(flags_off),
            "dynamic_update_true_rate": sum(flags_on) / len(flags_on),
            "mcnemar_true_vs_false": mcnemar_exact_test(flags_on, flags_off),
        },
        "exp_a1": {
            "total_trials": total_a1,
            "within_3_questions_rate": within_3_correct / max(1, total_a1),
            "within_3_ci95": list(clopper_pearson_ci(within_3_correct, max(1, total_a1))),
            "trials": a1_trials,
            "downstream_sort_t2_subset": {
                "n_items": len(t2_sub),
                "unspecified_tau": tau_unspec,
                "elicited_criterion_only_tau": tau_crit_only,
                "elicited_with_anchors_tau": tau_with_anchors,
                "tau_gain_criterion_only": tau_crit_only - tau_unspec,
                "tau_gain_with_anchors": tau_with_anchors - tau_unspec,
            },
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="小規模ドライラン")
    args = parser.parse_args()

    res = run_benchmark(dry_run=args.dry_run)
    if args.dry_run:
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return

    RESULTS_PATH.write_text(json.dumps(res, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Saved results to {RESULTS_PATH}")
    print(
        json.dumps(
            {
                "F1_kw_tfidf_id": res["exp_f1"]["keyword_tfidf"]["id_accuracy"],
                "F1_emb_id": res["exp_f1"]["embedding_centroid_knn"]["id_accuracy"],
                "F1_llm_id": res["exp_f1"]["llm_summary_json"]["id_accuracy"],
                "F1_view_b_id": res["exp_f1"]["system1_view_b"]["id_accuracy"],
                "F1_view_b_ood": res["exp_f1"]["system1_view_b"]["ood_recall"],
                "A1_within_3_rate": res["exp_a1"]["within_3_questions_rate"],
                "A1_unspec_vs_crit": [
                    res["exp_a1"]["downstream_sort_t2_subset"]["unspecified_tau"],
                    res["exp_a1"]["downstream_sort_t2_subset"]["elicited_criterion_only_tau"],
                ],
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
