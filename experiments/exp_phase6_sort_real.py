"""Phase 6-R（査読リバリデーション対応）Track A 実機ベンチマーク（Exp S1〜S3）。

査読修正点:
1. タイトル連番リーク完全撤去済みデータセット（phase6_datasets.py Rev.2）を使用。
2. _extract_then_sort_llm に ProxyHandler({}) と堅牢 429 リトライを導入し、通信エラーによる
   UNKNOWN 汚染を根絶（失敗バッチ数を明示記録）。
3. シード数を 5 シード（42..46）へ拡充し、全 4 手法（llm_pairwise 含む）を全シードで公平比較。
4. Exp S3 は短文（Task T2）と長文（Task T2-Long, 約 8〜10 倍長）の両方で
   full_text_always / progressive_always / adaptive_progressive (ratio>=3.0) を比較する。
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Sequence, Tuple

from experiments.llm_baseline_client import GeminiGenerativeBaselineClient
from experiments.phase6_datasets import (
    build_task_t1_dataset,
    build_task_t2_dataset,
    build_task_t2_long_dataset,
)
from systemone_pathfinder.client import DecisionClient, SystemOneHttpClient, SystemOneResponse
from systemone_pathfinder.config import load_dotenv
from systemone_pathfinder.decision_sort import (
    DecisionSorter,
    SortItem,
    kendall_tau,
    spearman_rho,
)
from systemone_pathfinder.providers import GeminiDecisionClient
from systemone_pathfinder.stats import bootstrap_ci, wilcoxon_signed_rank_test

RESULTS_PATH = Path(__file__).resolve().parent / "phase6_sort_results.json"


class _PacedClient:
    """QPS 制限回避用の最小間隔ペーシングラッパー。"""

    def __init__(self, inner: DecisionClient, min_interval_sec: float = 0.25) -> None:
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


def _pointwise_sort(
    client: DecisionClient,
    items: Sequence[SortItem],
    criterion: str,
    batch_size: int = 10,
    max_api_calls: int = 50,
) -> Dict[str, Any]:
    """単項 noul バッチ（Exp 5 型 Pointwise）でアイテムをソートする。"""
    scored: List[Tuple[str, float]] = []
    api_calls = 0
    total_lat = 0.0
    in_tok = 0
    out_tok = 0

    for start in range(0, len(items), batch_size):
        if api_calls >= max_api_calls:
            for it in items[start:]:
                scored.append((it.item_id, 0.5))
            break
        batch = items[start : start + batch_size]
        lines = "\n".join(
            f"- Item {i} ({it.title}): {it.preview_text[:250]}"
            for i, it in enumerate(batch)
        )
        state = f"Criterion: {criterion}\nDocuments:\n{lines}"
        questions = {
            f"late_{i}": {
                "type": "noul",
                "instructions": (
                    f"Under the Criterion '{criterion}', does Item {i} ({it.title}) "
                    "belong to the LATER / FINAL half of the sequence?"
                ),
            }
            for i, it in enumerate(batch)
        }
        resp = client.decide(state=state, questions=questions)
        api_calls += 1
        total_lat += resp.latency_ms
        in_tok += resp.input_tokens
        out_tok += resp.output_tokens
        for i, it in enumerate(batch):
            ans = resp.answers.get(f"late_{i}", {})
            p = float(ans.get("noul", ans.get("probability", 0.5)) or 0.5)
            scored.append((it.item_id, p))

    scored.sort(key=lambda x: x[1])
    return {
        "ordered_ids": [x[0] for x in scored],
        "api_calls": api_calls,
        "rtt_rounds": api_calls,
        "total_latency_ms": total_lat,
        "total_input_tokens": in_tok,
        "total_output_tokens": out_tok,
    }


def _extract_then_sort_llm(
    api_key: str,
    items: Sequence[SortItem],
    task_type: str,
    model: str = "gemini-3.5-flash-lite",
    batch_size: int = 10,
) -> Dict[str, Any]:
    """汎用 LLM で O(N) の絶対ソートキー（日付等）を抽出し、通常ソートする仮想敵ベースライン。"""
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
    extracted_keys: Dict[str, str] = {}
    api_calls = 0
    failed_batches = 0
    net_lat_ms = 0.0
    rate_limit_wait_ms = 0.0
    in_tok = 0
    out_tok = 0

    for start in range(0, len(items), batch_size):
        batch = items[start : start + batch_size]
        doc_lines = "\n".join(
            f'- "{it.item_id}": {it.full_text[:450]}'
            for it in batch
        )
        if task_type == "T1":
            prompt = (
                "Extract the chronological date from each document and convert it to ISO format YYYY-MM-DD "
                "(approximate month/season if needed, e.g. spring=04-01, summer=07-20, autumn=10-15, year-end=12-20). "
                "Return ONLY a valid JSON object mapping each item_id to its YYYY-MM-DD string.\n\n"
                f"{doc_lines}"
            )
        else:
            prompt = (
                "Extract an explicit ISO date (YYYY-MM-DD) or explicit version number if written in each document; "
                "if no explicit date/version is written, return 'UNKNOWN'. "
                "Return ONLY a valid JSON object mapping each item_id to a string.\n\n"
                f"{doc_lines}"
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
        ok = False
        for attempt in range(6):
            t0 = time.perf_counter()
            try:
                with opener.open(req, timeout=30.0) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                net_lat_ms += (time.perf_counter() - t0) * 1000.0
                ok = True
                break
            except urllib.error.HTTPError as exc:
                err_body = exc.read().decode("utf-8", errors="replace")
                if exc.code in (429, 503) and attempt < 5:
                    wait_s = _parse_retry_sec(err_body, attempt)
                    time.sleep(wait_s)
                    rate_limit_wait_ms += wait_s * 1000.0
                    continue
                raise RuntimeError(f"extract_then_sort HTTP {exc.code}: {err_body}") from exc
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
                if attempt < 5:
                    wait_s = min(30.0, float(2 ** (attempt + 1)))
                    time.sleep(wait_s)
                    rate_limit_wait_ms += wait_s * 1000.0
                    continue
                failed_batches += 1
        api_calls += 1
        if not ok:
            for it in batch:
                extracted_keys[it.item_id] = "UNKNOWN"
            continue

        usage = data.get("usageMetadata", {})
        in_tok += int(usage.get("promptTokenCount", 0) or 0)
        out_tok += int(usage.get("candidatesTokenCount", 0) or 0)

        raw_text = ""
        cands = data.get("candidates", [])
        if cands:
            parts = cands[0].get("content", {}).get("parts", [])
            raw_text = "".join(str(p.get("text", "")) for p in parts if isinstance(p, dict))
        parsed: Dict[str, Any] = {}
        try:
            obj = json.loads(raw_text)
            if isinstance(obj, dict):
                parsed = obj
        except json.JSONDecodeError:
            m = re.search(r"\{.*\}", raw_text, re.DOTALL)
            if m:
                try:
                    obj = json.loads(m.group(0))
                    if isinstance(obj, dict):
                        parsed = obj
                except json.JSONDecodeError:
                    pass

        for it in batch:
            val = str(parsed.get(it.item_id, "UNKNOWN"))
            extracted_keys[it.item_id] = val

    ordered = sorted(
        items,
        key=lambda it: (
            extracted_keys.get(it.item_id, "UNKNOWN") == "UNKNOWN",
            extracted_keys.get(it.item_id, "ZZZZ"),
            it.title,
        ),
    )
    return {
        "ordered_ids": [it.item_id for it in ordered],
        "extracted_keys": extracted_keys,
        "api_calls": api_calls,
        "rtt_rounds": api_calls,
        "failed_batches": failed_batches,
        "total_latency_ms": net_lat_ms,
        "rate_limit_wait_ms": rate_limit_wait_ms,
        "total_input_tokens": in_tok,
        "total_output_tokens": out_tok,
    }


def _shuffle_items(items: Sequence[SortItem], seed: int) -> List[SortItem]:
    rng = random.Random(seed)
    out = list(items)
    rng.shuffle(out)
    return out


def run_benchmark(
    dry_run: bool = False,
    seeds_override: Sequence[int] | None = None,
    skip_llm_baselines: bool = False,
    skip_s3: bool = False,
) -> Dict[str, Any]:
    """Exp S1〜S3（短文＋長文）を実行する。

    Args:
        dry_run: 5 件・1 シードの疎通確認モード。
        seeds_override: S1/S2/S3 で使うシード列（未指定は既定の 42..46）。
        skip_llm_baselines: Extract-then-Sort と LLM Pairwise を省略する（生成クォータ節約）。
        skip_s3: Exp S3（Progressive Context）を省略する。
    """
    load_dotenv(Path(".env"))
    api_key = os.getenv("DECIDER_API_KEY") or os.getenv("GEMINI_API_KEY") or ""
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY / DECIDER_API_KEY is not set in .env")

    local_s1 = SystemOneHttpClient(endpoint="http://127.0.0.1:8001", model="strands-decider-e2b", timeout_sec=2.0)
    local_ok = local_s1.health_check()

    raw_s1 = GeminiDecisionClient(api_key=api_key, model="gemini-decision-1", timeout_sec=20.0)
    s1_client = _PacedClient(raw_s1, min_interval_sec=0.25)
    llm_client = GeminiGenerativeBaselineClient(api_key=api_key, model="gemini-3.5-flash-lite", timeout_sec=30.0)

    t1_all, t1_true_all = build_task_t1_dataset(seed=42)
    t2_all, t2_true_all = build_task_t2_dataset(seed=42)
    t2_long_all, t2_long_true_all = build_task_t2_long_dataset(seed=42)

    if dry_run:
        def _slice5(items: Sequence[SortItem], true_ord: Sequence[str]) -> Tuple[List[SortItem], List[str]]:
            sub = set(true_ord[:5])
            return [it for it in items if it.item_id in sub], [tid for tid in true_ord if tid in sub]

        t1_items, t1_true = _slice5(t1_all, t1_true_all)
        t2_items, t2_true = _slice5(t2_all, t2_true_all)
        t2_long_items, t2_long_true = _slice5(t2_long_all, t2_long_true_all)
        seeds = [42]
        max_calls = 40
    else:
        t1_items, t1_true = t1_all, t1_true_all
        t2_items, t2_true = t2_all, t2_true_all
        t2_long_items, t2_long_true = t2_long_all, t2_long_true_all
        seeds = list(seeds_override) if seeds_override else [42, 43, 44, 45, 46]
        max_calls = 300

    crit_t1 = "Sort chronologically from oldest date to newest date."
    crit_t2 = "Sort from earlier prerequisite/cause/draft to later follow-up/revised/final version."

    def eval_task(
        task_name: str,
        base_items: Sequence[SortItem],
        true_order: Sequence[str],
        criterion: str,
        task_code: str,
    ) -> Dict[str, Any]:
        extract_runs: List[Dict[str, Any]] = []
        pointwise_runs: List[Dict[str, Any]] = []
        mp_s1_runs: List[Dict[str, Any]] = []
        mp_llm_runs: List[Dict[str, Any]] = []

        for s in seeds:
            print(f"  [{task_name}] seed={s}...", flush=True)
            cur_items = _shuffle_items(base_items, seed=s)

            # 1) Extract-then-Sort (汎用 LLM O(N))
            if not skip_llm_baselines:
                ext = _extract_then_sort_llm(api_key, cur_items, task_type=task_code)
                ext["tau"] = kendall_tau(true_order, ext["ordered_ids"])
                ext["rho"] = spearman_rho(true_order, ext["ordered_ids"])
                ext["top1_latest"] = ext["ordered_ids"][-1] == true_order[-1]
                extract_runs.append(ext)

            # 2) Pointwise S1
            pw = _pointwise_sort(s1_client, cur_items, criterion=criterion, max_api_calls=max_calls)
            pw["tau"] = kendall_tau(true_order, pw["ordered_ids"])
            pw["rho"] = spearman_rho(true_order, pw["ordered_ids"])
            pw["top1_latest"] = pw["ordered_ids"][-1] == true_order[-1]
            pointwise_runs.append(pw)

            # 3) Multi-Pivot + HodgeRank S1 (適応ゲート: ratio>=3.0)
            sorter_s1 = DecisionSorter(
                client=s1_client,
                max_api_calls=max_calls,
                leaf_size=8,
                num_pivots=7,
                amb_margin=0.15,
                adaptive_stage2_ratio=3.0,
                seed=s,
            )
            plan_s1 = sorter_s1.sort(cur_items, criterion=criterion)
            mp_s1_runs.append(
                {
                    "tau": kendall_tau(true_order, plan_s1.ordered_ids),
                    "rho": spearman_rho(true_order, plan_s1.ordered_ids),
                    "top1_latest": plan_s1.ordered_ids[-1] == true_order[-1],
                    "curl_ratio": plan_s1.curl_ratio,
                    "api_calls": plan_s1.api_calls,
                    "rtt_rounds": plan_s1.rtt_rounds,
                    "stage2_escalations": plan_s1.stage2_escalations,
                    "total_latency_ms": plan_s1.total_latency_ms,
                    "total_input_tokens": plan_s1.total_input_tokens,
                    "total_output_tokens": plan_s1.total_output_tokens,
                }
            )

            # 4) 汎用 LLM Pairwise（全シードで公平比較）
            if not skip_llm_baselines:
                sorter_llm = DecisionSorter(
                    client=llm_client,
                    max_api_calls=max_calls,
                    leaf_size=8,
                    num_pivots=7,
                    amb_margin=0.15,
                    adaptive_stage2_ratio=3.0,
                    seed=s,
                )
                plan_llm = sorter_llm.sort(cur_items, criterion=criterion)
                mp_llm_runs.append(
                    {
                        "tau": kendall_tau(true_order, plan_llm.ordered_ids),
                        "rho": spearman_rho(true_order, plan_llm.ordered_ids),
                        "top1_latest": plan_llm.ordered_ids[-1] == true_order[-1],
                        "curl_ratio": plan_llm.curl_ratio,
                        "api_calls": plan_llm.api_calls,
                        "rtt_rounds": plan_llm.rtt_rounds,
                        "stage2_escalations": plan_llm.stage2_escalations,
                        "total_latency_ms": plan_llm.total_latency_ms,
                        "total_input_tokens": plan_llm.total_input_tokens,
                        "total_output_tokens": plan_llm.total_output_tokens,
                    }
                )

        def _agg(runs: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
            if not runs:
                return {"n_runs": 0, "runs": []}
            taus = [r["tau"] for r in runs]
            rhos = [r["rho"] for r in runs]
            lats = [r["total_latency_ms"] for r in runs]
            return {
                "tau_mean": sum(taus) / len(taus),
                "tau_ci95": list(bootstrap_ci(taus, seed=42)) if len(taus) > 1 else [taus[0], taus[0]],
                "rho_mean": sum(rhos) / len(rhos),
                "top1_latest_acc": sum(1 for r in runs if r["top1_latest"]) / len(runs),
                "latency_ms_mean": sum(lats) / len(lats),
                "api_calls_mean": sum(r["api_calls"] for r in runs) / len(runs),
                "rtt_rounds_mean": sum(r["rtt_rounds"] for r in runs) / len(runs),
                "total_input_tokens_mean": sum(r["total_input_tokens"] for r in runs) / len(runs),
                "total_output_tokens_mean": sum(r["total_output_tokens"] for r in runs) / len(runs),
                "runs": runs,
            }

        return {
            "task": task_name,
            "n_items": len(base_items),
            "n_seeds": len(seeds),
            "extract_then_sort_llm": _agg(extract_runs),
            "pointwise_s1": _agg(pointwise_runs),
            "multipivot_hodgerank_s1": _agg(mp_s1_runs),
            "llm_pairwise": _agg(mp_llm_runs),
        }

    print(f"[Exp S1/S2] Running Task T1 (dry_run={dry_run}, N={len(t1_items)})...", flush=True)
    res_t1 = eval_task("Task T1 (Absolute Date Key)", t1_items, t1_true, crit_t1, "T1")
    print(f"[Exp S1/S2] Running Task T2 (dry_run={dry_run}, N={len(t2_items)})...", flush=True)
    res_t2 = eval_task("Task T2 (Relative Dependency & Latest Version)", t2_items, t2_true, crit_t2, "T2")

    # ------------------------------------------------------------------
    # Exp S3: Progressive Context アブレーション（短文 vs 長文 × 適応ゲート）
    # ------------------------------------------------------------------
    def _eval_s3_corpus(label: str, items: Sequence[SortItem], true_order: Sequence[str], s3_seeds: Sequence[int]) -> Dict[str, Any]:
        print(f"[Exp S3] Running {label} (N={len(items)})...", flush=True)
        full_runs: List[Dict[str, Any]] = []
        prog_always_runs: List[Dict[str, Any]] = []
        prog_adaptive_runs: List[Dict[str, Any]] = []

        for s in s3_seeds:
            shuf = _shuffle_items(items, s)
            # 1) 全文常時入力（force_full_context=True）
            s_full = DecisionSorter(
                s1_client, max_api_calls=max_calls, leaf_size=8, num_pivots=7,
                amb_margin=0.0, force_full_context=True, stage2_max_chars=2400, seed=s,
            )
            p_full = s_full.sort(shuf, criterion=crit_t2)
            full_runs.append({
                "tau": kendall_tau(true_order, p_full.ordered_ids),
                "stage2_escalations": p_full.stage2_escalations,
                "total_input_tokens": p_full.total_input_tokens,
                "total_latency_ms": p_full.total_latency_ms,
            })

            # 2) 常時 Progressive（ratio=0.0）
            s_pa = DecisionSorter(
                s1_client, max_api_calls=max_calls, leaf_size=8, num_pivots=7,
                amb_margin=0.15, adaptive_stage2_ratio=0.0, stage1_max_chars=300, stage2_max_chars=2400, seed=s,
            )
            p_pa = s_pa.sort(shuf, criterion=crit_t2)
            prog_always_runs.append({
                "tau": kendall_tau(true_order, p_pa.ordered_ids),
                "stage2_escalations": p_pa.stage2_escalations,
                "total_input_tokens": p_pa.total_input_tokens,
                "total_latency_ms": p_pa.total_latency_ms,
            })

            # 3) 適応ゲート Progressive（ratio>=3.0）
            s_ad = DecisionSorter(
                s1_client, max_api_calls=max_calls, leaf_size=8, num_pivots=7,
                amb_margin=0.15, adaptive_stage2_ratio=3.0, stage1_max_chars=300, stage2_max_chars=2400, seed=s,
            )
            p_ad = s_ad.sort(shuf, criterion=crit_t2)
            prog_adaptive_runs.append({
                "tau": kendall_tau(true_order, p_ad.ordered_ids),
                "stage2_escalations": p_ad.stage2_escalations,
                "total_input_tokens": p_ad.total_input_tokens,
                "total_latency_ms": p_ad.total_latency_ms,
            })

        def _agg3(runs: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
            return {
                "tau_mean": sum(r["tau"] for r in runs) / len(runs),
                "stage2_escalations_mean": sum(r["stage2_escalations"] for r in runs) / len(runs),
                "input_tokens_mean": sum(r["total_input_tokens"] for r in runs) / len(runs),
                "latency_ms_mean": sum(r["total_latency_ms"] for r in runs) / len(runs),
                "runs": runs,
            }

        af = _agg3(full_runs)
        apa = _agg3(prog_always_runs)
        aad = _agg3(prog_adaptive_runs)
        return {
            "corpus": label,
            "avg_full_to_preview_ratio": sum(len(it.full_text) / max(1, len(it.preview_text)) for it in items) / len(items),
            "full_text_always": af,
            "progressive_always": apa,
            "adaptive_progressive_ratio3": aad,
            "adaptive_token_reduction_vs_full": 1.0 - (aad["input_tokens_mean"] / af["input_tokens_mean"]) if af["input_tokens_mean"] > 0 else 0.0,
            "adaptive_latency_reduction_vs_full": 1.0 - (aad["latency_ms_mean"] / af["latency_ms_mean"]) if af["latency_ms_mean"] > 0 else 0.0,
        }

    s3_short = s3_long = None
    if not skip_s3:
        s3_seeds = seeds[:1] if dry_run else seeds[:3]
        s3_short = _eval_s3_corpus("Task T2 Short (150-300 chars)", t2_items, t2_true, s3_seeds)
        s3_long = _eval_s3_corpus("Task T2 Long (2000+ chars, 8-10x ratio)", t2_long_items, t2_long_true, s3_seeds)

    return {
        "revalidation_version": "Phase 6-R",
        "dry_run": dry_run,
        "environment": {
            "cloud_system1_model": "gemini-decision-1",
            "llm_baseline_model": "gemini-3.5-flash-lite",
            "local_strands_decider_e2b": "connected" if local_ok else "unreachable (http://127.0.0.1:8001/health timed out; omitted without placeholder values)",
        },
        "exp_s1_s2": {
            "task_t1": res_t1,
            "task_t2": res_t2,
            "t2_wilcoxon_mp_vs_pointwise": wilcoxon_signed_rank_test(
                [r["tau"] for r in res_t2["multipivot_hodgerank_s1"]["runs"]],
                [r["tau"] for r in res_t2["pointwise_s1"]["runs"]],
            ),
            "t2_wilcoxon_mp_vs_extract": (
                wilcoxon_signed_rank_test(
                    [r["tau"] for r in res_t2["multipivot_hodgerank_s1"]["runs"]],
                    [r["tau"] for r in res_t2["extract_then_sort_llm"]["runs"]],
                )
                if res_t2["extract_then_sort_llm"]["runs"]
                else None
            ),
            "t2_wilcoxon_mp_vs_llm_pairwise": (
                wilcoxon_signed_rank_test(
                    [r["tau"] for r in res_t2["multipivot_hodgerank_s1"]["runs"]],
                    [r["tau"] for r in res_t2["llm_pairwise"]["runs"]],
                )
                if res_t2["llm_pairwise"]["runs"]
                else None
            ),
        },
        "exp_s3": (
            {"short_corpus": s3_short, "long_corpus": s3_long} if not skip_s3 else None
        ),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="5件のみの疎通確認ドライラン")
    parser.add_argument("--seeds", type=int, nargs="+", default=None, help="S1/S2/S3 のシード列（既定 42..46）")
    parser.add_argument("--skip-llm-baselines", action="store_true", help="Extract-then-Sort と LLM Pairwise を省略する")
    parser.add_argument("--skip-s3", action="store_true", help="Exp S3 を省略する")
    parser.add_argument("--out", type=Path, default=RESULTS_PATH, help="結果 JSON の出力先")
    args = parser.parse_args()

    res = run_benchmark(
        dry_run=args.dry_run,
        seeds_override=args.seeds,
        skip_llm_baselines=args.skip_llm_baselines,
        skip_s3=args.skip_s3,
    )
    if args.dry_run:
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return

    args.out.write_text(json.dumps(res, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Saved results to {args.out}")
    brief: Dict[str, Any] = {
        "T1_mp_s1_tau": res["exp_s1_s2"]["task_t1"]["multipivot_hodgerank_s1"]["tau_mean"],
        "T2_pointwise_tau": res["exp_s1_s2"]["task_t2"]["pointwise_s1"]["tau_mean"],
        "T2_mp_s1_tau": res["exp_s1_s2"]["task_t2"]["multipivot_hodgerank_s1"]["tau_mean"],
    }
    if res["exp_s1_s2"]["task_t2"]["extract_then_sort_llm"]["runs"]:
        brief["T2_extract_tau"] = res["exp_s1_s2"]["task_t2"]["extract_then_sort_llm"]["tau_mean"]
    if res["exp_s1_s2"]["task_t2"]["llm_pairwise"]["runs"]:
        brief["T2_llm_pairwise_tau"] = res["exp_s1_s2"]["task_t2"]["llm_pairwise"]["tau_mean"]
    if res["exp_s3"]:
        brief["S3_long_adaptive_token_reduction"] = res["exp_s3"]["long_corpus"]["adaptive_token_reduction_vs_full"]
    print(json.dumps(brief, indent=2))


if __name__ == "__main__":
    main()
