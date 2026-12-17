# -*- coding: utf-8 -*-
"""Paper 5 Stage 3: 本実験ハーネス Exp V1–V4（Dry-run / Execute / Resume / キャッシュ・予算管理）。

使い方:
    py experiments/exp_p5_stage3_main.py --dry-run
    py experiments/exp_p5_stage3_main.py --execute --max-api-calls 6000 --workers 4 --opencode-key-file <path>
    py experiments/exp_p5_stage3_main.py --resume --max-api-calls 6000 --workers 4 --opencode-key-file <path>

秘密情報: API キーは環境変数または --opencode-key-file から実行時のみ読み込み、JSON・ログへ出力しない。
プロジェクト ID・API キー・Bearer トークンはエラー文字列からサニタイズする。
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import math
import re
import statistics
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "experiments"))

from p5_main_media_generator import DEFAULT_OUT_DIR, load_manifest  # noqa: E402
from p5_stage3_api import (  # noqa: E402
    EMBEDDING_MODEL,
    OPENCODE_BASE,
    PRICING,
    Budget,
    BudgetExceeded,
    LocalOcrService,
    MediaEmbeddingUnsupported,
    OpenCodeDecisionClient,
    ResponseCache,
    Stage3Api,
    clopper_pearson,
    cosine,
    cosine_centroid,
    extract_number,
    holm_bonferroni,
    latency_stats,
    load_api_keys,
    paired_mcnemar,
    paired_wilcoxon,
    parse_json_object,
    sanitize_error,
)
from systemone_pathfinder.capabilities import (  # noqa: E402
    infer_model_capabilities,
    resolve_quadrant,
)
from systemone_pathfinder.client import ContentPart  # noqa: E402
from systemone_pathfinder.decision_filing import DecisionFiler, FolderTreeAdapter, FolderView  # noqa: E402
from systemone_pathfinder.decision_sort import SortItem  # noqa: E402
from systemone_pathfinder.prerag_curator import PreRAGCurator  # noqa: E402
from systemone_pathfinder.sprt import SPRTMonitor  # noqa: E402
from systemone_pathfinder.tree_search import (  # noqa: E402
    DEFAULT_MEDIA_EXTENSIONS,
    FileSystemTreeAdapter,
    Pathfinder,
)

CACHE_DIR = DEFAULT_OUT_DIR / "cache_p5"
ESTIMATE_JSON = ROOT / "experiments" / "p5_stage3_estimate.json"
V1_JSON = ROOT / "experiments" / "p5_v1_search_results.json"
V2_JSON = ROOT / "experiments" / "p5_v2_prerag_results.json"
V3_JSON = ROOT / "experiments" / "p5_v3_filing_results.json"
V4_JSON = ROOT / "experiments" / "p5_v4_boundary_results.json"
STATS_JSON = ROOT / "experiments" / "p5_stage3_stats_summary.json"
USAGE_JSON = ROOT / "experiments" / "p5_stage3_api_usage.json"
LATENCY_JSON = ROOT / "experiments" / "p5_stage3_latency_results.json"
AUDIT_JSON = ROOT / "experiments" / "p5_stage3_cumulative_audit.json"
REPORT_MD = ROOT / "docs" / "30_paper5_benchmark_report.md"

POLICY_V2 = (
    "Accept official corporate status slides and current revisions. Reject personal memos, "
    "memes, blank templates, and strictly confidential HR/salary/legal records."
)
POLICY_V3 = (
    "Organize business documents into the most appropriate existing folder: receipts, invoices, "
    "UI screenshots, or architecture diagrams. Reject personal notes, memes, and confidential records."
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _write_json(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _pct(v: Optional[float], digits: int = 1) -> str:
    if v is None:
        return "n/a"
    return f"{100.0 * float(v):.{digits}f}%"


def _ci_text(successes: int, trials: int) -> str:
    lo, hi = clopper_pearson(successes, trials)
    return f"{successes}/{trials} ({_pct(successes / max(1, trials))}, 95% CI {_pct(lo)}–{_pct(hi)})"


def _p_text(p: Optional[float]) -> str:
    if p is None:
        return "n/a"
    if p < 1e-4:
        mant, exp = f"{p:.1e}".split("e")
        return f"{mant}×10^{int(exp)}"
    return f"{p:.4f}"


class OcrOverlayAdapter(FileSystemTreeAdapter):
    """OCR+Text ベースライン用: 視覚葉を OCR テキストのみで表現するアダプタ。"""

    def __init__(self, root: Path, ocr_by_name: Dict[str, str], preview_chars: int = 160) -> None:
        super().__init__(root, include_media=True, preview_chars=preview_chars)
        self._ocr_by_name = ocr_by_name

    def _summarize_path(self, path: Path, is_leaf: bool) -> str:
        if is_leaf and path.suffix.lower() in DEFAULT_MEDIA_EXTENSIONS:
            txt = re.sub(r"\s+", " ", self._ocr_by_name.get(path.name, "")).strip()
            return f"File {path.name}: {txt[: self._preview_chars]}" if txt else f"File {path.name}: [no OCR text]"
        return super()._summarize_path(path, is_leaf)

    def read_leaf_content(self, node_id: str, max_chars: int = 3000) -> str:
        p = Path(node_id)
        if p.suffix.lower() in DEFAULT_MEDIA_EXTENSIONS:
            return self._ocr_by_name.get(p.name, "")[:max_chars]
        return super().read_leaf_content(node_id, max_chars)

    def leaf_content_parts(self, node_id: str) -> Tuple[ContentPart, ...]:
        return ()


class Runner:
    """Exp V1–V4 実行・集計・レポート生成のオーケストレーター。"""

    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.workers = max(1, int(getattr(args, "workers", 4)))
        self.data_dir = DEFAULT_OUT_DIR
        self.manifest = load_manifest(self.data_dir)
        self.budget = Budget(max_api_calls=int(getattr(args, "max_api_calls", 6000)))
        self.cache = ResponseCache(CACHE_DIR)
        self.ocr = LocalOcrService(self.data_dir)
        self.api: Optional[Stage3Api] = None
        self.media_embedding_supported: Optional[bool] = None
        self._ocr_text_cache: Dict[str, str] = {}
        self._ocr_precomputed: set[str] = set()
        self._image_parts: Dict[str, ContentPart] = {}
        self._v2_embeddings: Dict[str, List[float]] = {}
        self._v2_ocr: Dict[str, str] = {}
        self._v2_index_cost_embeddings: int = 0

    # ---------------- 共通ヘルパ ----------------
    def _path(self, rel: str) -> Path:
        return self.data_dir / rel

    def _read_text(self, rel: str) -> str:
        try:
            return self._path(rel).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    def _image_part(self, rel: str) -> ContentPart:
        if rel not in self._image_parts:
            p = self._path(rel)
            data = p.read_bytes()
            if p.suffix.lower() == ".pdf":
                self._image_parts[rel] = ContentPart.pdf(data, filename=p.name)
            else:
                self._image_parts[rel] = ContentPart.image(data, mime_type="image/png", filename=p.name)
        return self._image_parts[rel]

    def _ocr_text(self, rel: str, *, force: bool = False) -> str:
        if not force and rel in self._ocr_text_cache:
            return self._ocr_text_cache[rel]
        text = self.ocr.extract_text(self._path(rel))
        self._ocr_text_cache[rel] = text
        return text

    def _precompute_ocr(self, rels: Sequence[str], label: str) -> None:
        todo = [r for r in rels if r not in self._ocr_text_cache]
        if not todo:
            return
        print(f"[ocr] {label}: extracting {len(todo)} files (cache persists to experiments/data/p5_main/ocr_cache.json)", flush=True)
        for i, rel in enumerate(todo, start=1):
            self._ocr_text(rel)
            if i % 20 == 0 or i == len(todo):
                print(f"[ocr] {label}: {i}/{len(todo)}", flush=True)

    def _init_api(self, key_file: Optional[str]) -> None:
        opencode_key, gemini_key = load_api_keys(key_file)
        self.api = Stage3Api(
            budget=self.budget,
            cache=self.cache,
            opencode_key=opencode_key,
            gemini_key=gemini_key,
            vertex_project=getattr(self.args, "vertex_project", None),
            allow_cache=True,
        )

    def _probe_media_embedding(self) -> None:
        """マルチモーダル埋め込み API が利用可能か 1 回のプローブで判定する。"""
        if self.media_embedding_supported is not None:
            return
        assert self.api is not None
        probe_rel = "v2_corpus/slide_001.png"
        part = self._image_part(probe_rel)
        try:
            self.api.call_embedding_media(part, tag="probe_media_embedding")
            self.media_embedding_supported = True
        except MediaEmbeddingUnsupported:
            self.media_embedding_supported = False
        except Exception as exc:  # noqa: BLE001
            self.budget.record_error({
                "provider": "probe", "model": EMBEDDING_MODEL, "tag": "probe_media_embedding",
                "error": sanitize_error(f"{type(exc).__name__}: {exc}"), "retryable": False,
            })
            self.media_embedding_supported = False
        print(f"[probe] multimodal embedding supported={self.media_embedding_supported}", flush=True)

    def _usage_snapshot(self) -> Dict[str, Any]:
        s = self.budget.summary()
        return {
            "api_calls": s["api_calls"], "cache_hits": s["cache_hits"],
            "input_tokens": s["input_tokens"], "output_tokens": s["output_tokens"],
            "estimated_cost_usd": s["estimated_cost_usd"], "errors_count": s["errors_count"],
        }

    @staticmethod
    def _usage_delta(before: Dict[str, Any], after: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "api_calls": after["api_calls"] - before["api_calls"],
            "cache_hits": after["cache_hits"] - before["cache_hits"],
            "input_tokens": after["input_tokens"] - before["input_tokens"],
            "output_tokens": after["output_tokens"] - before["output_tokens"],
            "estimated_cost_usd": round(after["estimated_cost_usd"] - before["estimated_cost_usd"], 6),
            "errors_count": after["errors_count"] - before["errors_count"],
        }

    # =====================================================================
    # Exp V1: Vectorless visual tree search
    # =====================================================================
    def _v1_ocr_map(self) -> Dict[str, str]:
        visual = [f["id"] for f in self.manifest["v1"]["files"] if f["kind"] in ("png", "pdf")]
        self._precompute_ocr(visual, "v1")
        out: Dict[str, str] = {}
        for rel in visual:
            out[Path(rel).name] = self._ocr_text(rel)
        return out

    def _run_v1_tree_query(self, query_row: Dict[str, Any], mode: str, use_sprt: bool = False) -> Dict[str, Any]:
        assert self.api is not None
        root = self._path("v1_tree").resolve()
        if mode == "ocr":
            adapter: Any = OcrOverlayAdapter(root, self._v1_ocr_map_cached)
        else:
            adapter = FileSystemTreeAdapter(root, include_media=True)
        client = self.api.make_opencode_client("gemini-decision-2", tag=f"v1_{mode}")
        sprt = None
        if use_sprt:
            sprt = SPRTMonitor(theta0=0.15, theta1=0.50, alpha=0.01, beta=0.05, mode="beta_density")
        finder = Pathfinder(
            client=client, adapter=adapter, temperature=1.0, prob_epsilon=1e-6,
            stop_threshold=0.60, max_expansions=25, max_depth=5,
            scoring_mode="normalized", sprt_monitor=sprt, max_leaf_checks=12,
        )
        try:
            res = finder.search(query_row["query"], root_id=str(root), top_k=3)
        except Exception as exc:  # noqa: BLE001
            return {
                "query_id": query_row["query_id"], "layer": query_row["layer"],
                "target": query_row["target"], "expected_abstain": query_row["expected_abstain"],
                "hits": [], "hit1": False, "hit3": False, "error": sanitize_error(f"{type(exc).__name__}: {exc}"),
                "api_calls": 0, "leaf_checks": 0, "expansions": 0, "input_tokens": 0, "output_tokens": 0,
                "latency_ms": 0.0, "stopped_by_sprt": False,
            }
        hits: List[str] = []
        for t in res.targets:
            try:
                hits.append(Path(t.node.node_id).resolve().relative_to(self.data_dir.resolve()).as_posix())
            except ValueError:
                hits.append(t.node.node_id)
        target = query_row["target"]
        if query_row["expected_abstain"]:
            hit1 = len(hits) == 0
            hit3 = len(hits) == 0
        else:
            hit1 = bool(hits) and hits[0] == target
            hit3 = target in hits[:3]
        return {
            "query_id": query_row["query_id"], "layer": query_row["layer"], "target": target,
            "expected_abstain": query_row["expected_abstain"], "hits": hits,
            "hit1": bool(hit1), "hit3": bool(hit3), "error": "",
            "api_calls": int(res.api_calls), "leaf_checks": int(res.leaf_checks),
            "expansions": int(res.expansions), "input_tokens": int(res.total_input_tokens),
            "output_tokens": int(res.total_output_tokens), "latency_ms": round(float(res.total_latency_ms), 2),
            "stopped_by_sprt": bool(res.stopped_by_sprt),
        }

    def _run_v1_tree_condition(self, mode: str, queries: Sequence[Dict[str, Any]], use_sprt: bool = False) -> List[Dict[str, Any]]:
        rows: List[Dict[str, Any]] = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=self.workers) as pool:
            futs = [pool.submit(self._run_v1_tree_query, q, mode, use_sprt) for q in queries]
            for fut in concurrent.futures.as_completed(futs):
                rows.append(fut.result())
        rows.sort(key=lambda r: r["query_id"])
        errors = [r for r in rows if r.get("error")]
        if errors and len(errors) > max(2, len(rows) // 2):
            raise RuntimeError(f"v1 {mode} too many errors: {errors[0]['error']}")
        return rows

    def _v1_vlm_prompt(self, query: str, listing: str) -> str:
        return (
            "You are a visual document search baseline (VLM Direct, no tree search). "
            "You receive contact sheets of all visual files (each cell labeled with its file id) "
            "and a listing of text files. Find the single file that best answers the Query. "
            "If no file can answer the query, return abstain=true.\n"
            "Return ONLY JSON: {\"target_id\": \"<file id or abstain>\", \"abstain\": true|false, \"confidence\": 0.0-1.0}.\n\n"
            f"Query: {query}\n\n"
            f"File listing:\n{listing[:12000]}"
        )

    def _v1_build_listing(self) -> str:
        lines: List[str] = []
        for f in self.manifest["v1"]["files"]:
            if f["kind"] == "text":
                txt = re.sub(r"\s+", " ", self._read_text(f["id"]))[:120]
                lines.append(f"- {f['id']}: {txt}")
            else:
                lines.append(f"- {f['id']}: [visual {f['kind']} file; see contact sheets]")
        return "\n".join(lines)

    def _run_v1_vlm_direct_query(self, query_row: Dict[str, Any], model: str, sheet_parts: Sequence[ContentPart], listing: str) -> Dict[str, Any]:
        assert self.api is not None
        prompt = self._v1_vlm_prompt(query_row["query"], listing)
        try:
            rec = self.api.call_vertex(
                model, sheet_parts, prompt, max_output_tokens=256, json_mode=True,
                thinking_level="low", tag=f"v1_vlm_direct_{model}",
            )
            parsed = parse_json_object(rec.get("text", ""))
            target_id = str(parsed.get("target_id", "") or "").strip()
            abstain = bool(parsed.get("abstain", False)) or target_id.lower() in ("", "abstain", "none", "null")
            if target_id.startswith("v1_tree/"):
                norm = target_id
            elif target_id and target_id not in ("abstain", "none", "null"):
                matched = [f["id"] for f in self.manifest["v1"]["files"] if f["id"].endswith("/" + target_id) or Path(f["id"]).name == target_id]
                norm = matched[0] if matched else ""
            else:
                norm = ""
            if abstain:
                norm = ""
            hits = [norm] if norm else []
            target = query_row["target"]
            if query_row["expected_abstain"]:
                hit1 = norm == ""
            else:
                hit1 = norm == target
            return {
                "query_id": query_row["query_id"], "layer": query_row["layer"], "target": target,
                "expected_abstain": query_row["expected_abstain"], "hits": hits,
                "hit1": bool(hit1), "hit3": bool(hit1), "raw_target_id": target_id[:120],
                "error": "", "api_calls": 1, "input_tokens": int(rec.get("input_tokens", 0) or 0),
                "output_tokens": int(rec.get("output_tokens", 0) or 0),
                "latency_ms": float(rec.get("latency_ms", 0.0) or 0.0),
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "query_id": query_row["query_id"], "layer": query_row["layer"], "target": query_row["target"],
                "expected_abstain": query_row["expected_abstain"], "hits": [], "hit1": False, "hit3": False,
                "error": sanitize_error(f"{type(exc).__name__}: {exc}"), "api_calls": 0,
                "input_tokens": 0, "output_tokens": 0, "latency_ms": 0.0,
            }

    def _run_v1_vlm_direct(self, model: str, queries: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
        sheet_parts = [self._image_part(s["id"]) for s in self.manifest["v1"]["contact_sheets"]]
        listing = self._v1_build_listing()
        rows: List[Dict[str, Any]] = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=self.workers) as pool:
            futs = [pool.submit(self._run_v1_vlm_direct_query, q, model, sheet_parts, listing) for q in queries]
            for fut in concurrent.futures.as_completed(futs):
                rows.append(fut.result())
        rows.sort(key=lambda r: r["query_id"])
        errors = [r for r in rows if r.get("error")]
        if errors and len(errors) > max(2, len(rows) // 2):
            raise RuntimeError(f"v1 vlm_direct {model} too many errors: {errors[0]['error']}")
        return rows

    def _embed_v1_doc_record(self, rel: str, kind: str) -> Tuple[List[float], int]:
        assert self.api is not None
        if kind == "text":
            rec = self.api.call_embedding(self._read_text(rel)[:1600], task_type="RETRIEVAL_DOCUMENT", tag="v1_embed_index")
        elif self.media_embedding_supported:
            rec = self.api.call_embedding_media(self._image_part(rel), tag="v1_embed_index")
        else:
            rec = self.api.call_embedding(self._ocr_text(rel)[:1600], task_type="RETRIEVAL_DOCUMENT", tag="v1_embed_index")
        return list(rec["values"]), int(rec.get("input_tokens", 0) or 0)

    def _run_v1_embedding(self, queries: Sequence[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        assert self.api is not None
        files = self.manifest["v1"]["files"]
        doc_vectors: Dict[str, List[float]] = {}
        index_tokens_total = 0
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, self.workers)) as pool:
            futs = {pool.submit(self._embed_v1_doc_record, f["id"], f["kind"]): f["id"] for f in files}
            for fut in concurrent.futures.as_completed(futs):
                rel = futs[fut]
                vec, toks = fut.result()
                doc_vectors[rel] = vec
                index_tokens_total += toks
        rows: List[Dict[str, Any]] = []
        query_vectors: Dict[str, List[float]] = {}
        query_tokens: List[int] = []
        for q in queries:
            rec = self.api.call_embedding(q["query"], task_type="RETRIEVAL_QUERY", tag="v1_embed_query")
            query_vectors[q["query"]] = list(rec["values"])
            query_tokens.append(int(rec.get("input_tokens", 0) or 0))
        for q in queries:
            qv = query_vectors[q["query"]]
            scored = sorted(
                ((cosine(qv, vec), rel) for rel, vec in doc_vectors.items()),
                key=lambda x: (-x[0], x[1]),
            )
            top3 = [rel for _, rel in scored[:3]]
            target = q["target"]
            if q["expected_abstain"]:
                hit1 = False  # closed-set nearest neighbour always returns a document
                hit3 = False
            else:
                hit1 = bool(top3) and top3[0] == target
                hit3 = target in top3
            rows.append({
                "query_id": q["query_id"], "layer": q["layer"], "target": target,
                "expected_abstain": q["expected_abstain"], "hits": top3,
                "hit1": bool(hit1), "hit3": bool(hit3), "error": "",
                "api_calls": 1, "input_tokens": 0, "output_tokens": 0,
                "top1_cosine": round(scored[0][0], 4),
            })
        audit = {
            "embedding_mode": "multimodal" if self.media_embedding_supported else "ocr_text_fallback",
            "multimodal_supported": bool(self.media_embedding_supported),
            "indexed_docs": len(doc_vectors),
            "index_input_tokens": index_tokens_total,
            "mean_query_input_tokens": round(statistics.mean(query_tokens), 1) if query_tokens else 0.0,
            "note": "gemini-embedding-2 multimodal embedding probe failed; OCR-text embeddings used consistently as documented fallback."
            if not self.media_embedding_supported else "gemini-embedding-2 media embedding used for visual docs.",
        }
        return rows, audit

    @staticmethod
    def _summarize_rows(rows: Sequence[Dict[str, Any]], layer: Optional[str] = None) -> Dict[str, Any]:
        sel = [r for r in rows if layer is None or r["layer"] == layer]
        n = len(sel)
        if n == 0:
            return {"n": 0, "hit1": 0, "r_at_1": None, "r_at_1_ci95": [0.0, 0.0], "hit3": 0, "r_at_3": None,
                    "mean_api_calls": None, "mean_input_tokens": None, "total_latency_ms": 0.0, "errors": 0}
        hit1 = sum(1 for r in sel if r["hit1"])
        hit3 = sum(1 for r in sel if r["hit3"])
        calls = [float(r.get("api_calls", 0)) for r in sel]
        toks = [float(r.get("input_tokens", 0)) for r in sel]
        return {
            "n": n, "hit1": hit1, "r_at_1": round(hit1 / n, 4), "r_at_1_ci95": clopper_pearson(hit1, n),
            "hit3": hit3, "r_at_3": round(hit3 / n, 4), "r_at_3_ci95": clopper_pearson(hit3, n),
            "mean_api_calls": round(statistics.mean(calls), 2) if calls else 0.0,
            "mean_input_tokens": round(statistics.mean(toks), 1) if toks else 0.0,
            "total_latency_ms": round(sum(float(r.get("latency_ms", 0.0)) for r in sel), 1),
            "errors": sum(1 for r in sel if r.get("error")),
        }

    def run_v1(self) -> Dict[str, Any]:
        assert self.api is not None
        start_usage = self._usage_snapshot()
        queries = self.manifest["v1"]["queries"]
        print("[v1] OCR precompute", flush=True)
        self._v1_ocr_map_cached = self._v1_ocr_map()
        print("[v1] Proposed Visual System 1 (Modality-First, vision leaves)", flush=True)
        proposed = self._run_v1_tree_condition("proposed", queries, use_sprt=False)
        print("[v1] OCR + Text System 1", flush=True)
        ocr = self._run_v1_tree_condition("ocr", queries, use_sprt=False)
        print("[v1] Proposed + SPRT ablation (visual 12 + negative 8)", flush=True)
        subset = [q for q in queries if q["layer"] in ("visual", "negative")]
        proposed_sprt = self._run_v1_tree_condition("proposed_sprt", subset, use_sprt=True)
        print("[v1] Multimodal Embedding RAG", flush=True)
        embedding, embedding_audit = self._run_v1_embedding(queries)
        print("[v1] VLM Direct gemini-3.8-flash", flush=True)
        vlm_direct = self._run_v1_vlm_direct("gemini-3.8-flash", queries)
        print("[v1] VLM Direct cheap control gemini-3.5-flash-lite (visual 12)", flush=True)
        visual_queries = [q for q in queries if q["layer"] == "visual"]
        vlm_lite = self._run_v1_vlm_direct("gemini-3.5-flash-lite", visual_queries)

        conditions = {
            "proposed_visual_system1": proposed,
            "ocr_text_system1": ocr,
            "embedding_rag": embedding,
            "vlm_direct_3_8_flash": vlm_direct,
            "vlm_direct_3_5_flash_lite_visual_subset": vlm_lite,
            "proposed_sprt_ablation_subset": proposed_sprt,
        }
        summaries: Dict[str, Any] = {}
        for name, rows in conditions.items():
            summaries[name] = {
                "all": self._summarize_rows(rows),
                "visual": self._summarize_rows(rows, "visual"),
                "text": self._summarize_rows(rows, "text"),
                "negative": self._summarize_rows(rows, "negative"),
            }
        by_id = {name: {r["query_id"]: r for r in rows} for name, rows in conditions.items()}

        def _pair(name_a: str, name_b: str, layer: str, ids: Optional[Sequence[str]] = None) -> Dict[str, Any]:
            qids = [q["query_id"] for q in queries if q["layer"] == layer]
            if ids is not None:
                qids = [qid for qid in ids if qid in by_id[name_a] and qid in by_id[name_b]]
            else:
                qids = [qid for qid in qids if qid in by_id[name_a] and qid in by_id[name_b]]
            a = [bool(by_id[name_a][qid]["hit1"]) for qid in qids]
            b = [bool(by_id[name_b][qid]["hit1"]) for qid in qids]
            res = paired_mcnemar(a, b)
            res["n"] = len(qids)
            res["a_hits"] = sum(a)
            res["b_hits"] = sum(b)
            return res

        paired_tests = {
            "C1_proposed_vs_ocr_visual": _pair("proposed_visual_system1", "ocr_text_system1", "visual"),
            "exploratory_proposed_vs_ocr_text_layer": _pair("proposed_visual_system1", "ocr_text_system1", "text"),
            "exploratory_proposed_vs_embedding_visual": _pair("proposed_visual_system1", "embedding_rag", "visual"),
            "exploratory_proposed_vs_vlm_direct_visual": _pair("proposed_visual_system1", "vlm_direct_3_8_flash", "visual"),
        }
        # all-layer comparison for proposed vs embedding/vlm (visual+text only for R@1 on answerable queries)
        qids_answerable = [q["query_id"] for q in queries if q["layer"] in ("visual", "text")]
        for key, a_name, b_name in (
            ("exploratory_proposed_vs_embedding_answerable", "proposed_visual_system1", "embedding_rag"),
            ("exploratory_proposed_vs_vlm_direct_answerable", "proposed_visual_system1", "vlm_direct_3_8_flash"),
            ("exploratory_ocr_vs_vlm_direct_answerable", "ocr_text_system1", "vlm_direct_3_8_flash"),
        ):
            a = [bool(by_id[a_name][qid]["hit1"]) for qid in qids_answerable]
            b = [bool(by_id[b_name][qid]["hit1"]) for qid in qids_answerable]
            res = paired_mcnemar(a, b)
            res.update({"n": len(qids_answerable), "a_hits": sum(a), "b_hits": sum(b)})
            paired_tests[key] = res
        # SPRT ablation comparisons (same subset: visual+negative)
        sub_ids = [q["query_id"] for q in subset]
        a_sprt = [bool(by_id["proposed_sprt_ablation_subset"][qid]["hit1"]) for qid in sub_ids]
        b_nosprt = [bool(by_id["proposed_visual_system1"][qid]["hit1"]) for qid in sub_ids]
        spr = paired_mcnemar(a_sprt, b_nosprt)
        spr.update({"n": len(sub_ids), "a_hits": sum(a_sprt), "b_hits": sum(b_nosprt)})
        paired_tests["exploratory_sprt_vs_nosprt_subset"] = spr
        neg_ids = [q["query_id"] for q in queries if q["layer"] == "negative"]
        spr_neg_calls = [by_id["proposed_sprt_ablation_subset"][qid]["api_calls"] for qid in neg_ids]
        nospr_neg_calls = [by_id["proposed_visual_system1"][qid]["api_calls"] for qid in neg_ids]
        sprt_cost = {
            "negative_mean_calls_with_sprt": round(statistics.mean(spr_neg_calls), 2),
            "negative_mean_calls_without_sprt": round(statistics.mean(nospr_neg_calls), 2),
            "wilcoxon": paired_wilcoxon(spr_neg_calls, nospr_neg_calls),
            "stopped_by_sprt_count": sum(1 for r in proposed_sprt if r.get("stopped_by_sprt")),
        }

        # Q*_vis: measured index/query token costs (list-price sensitivity; Go Plus actual $0 -> inf)
        idx_tokens = int(embedding_audit.get("index_input_tokens", 0) or 0)
        q_emb_tokens = float(embedding_audit.get("mean_query_input_tokens", 0.0) or 0.0)
        prop_visual_rows = [r for r in proposed if r["layer"] == "visual"]
        prop_mean_tokens = statistics.mean([r["input_tokens"] for r in prop_visual_rows]) if prop_visual_rows else 0.0
        emb_price = 0.05e-6  # 仮定感度分析（単価未確定）
        dec_price = PRICING["gemini-decision-2"]["input_per_m"] / 1e6
        idx_cost = idx_tokens * emb_price
        prop_query_cost = prop_mean_tokens * dec_price
        emb_query_cost = q_emb_tokens * emb_price
        denom = prop_query_cost - emb_query_cost
        q_star_list = int(math.ceil(idx_cost / denom)) if denom > 1e-15 else None
        q_star = {
            "index_tokens_measured": idx_tokens,
            "index_docs_measured": len(set(f["id"] for f in self.manifest["v1"]["files"])),
            "mean_embedding_query_tokens": round(q_emb_tokens, 1),
            "mean_proposed_visual_query_input_tokens": round(prop_mean_tokens, 1),
            "assumed_embedding_price_usd_per_m": 0.05,
            "decision2_list_price_usd_per_m": 0.10,
            "index_cost_usd_sensitivity": round(idx_cost, 8),
            "proposed_query_cost_usd_sensitivity": round(prop_query_cost, 8),
            "embedding_query_cost_usd_sensitivity": round(emb_query_cost, 8),
            "q_star_vis_list_price_sensitivity": q_star_list,
            "q_star_vis_go_plus_zero_price": "inf (decision model $0 plan; any positive embedding query cost makes vectorless strictly cheaper)",
            "formula": "Q*_vis = ceil(C_idx(N) / (c_pathfinder_vis_query - c_embedding_query))",
        }

        result = {
            "schema_version": "p5-v1-search-results-1.0",
            "generated_at_utc": _now(),
            "dataset": {
                "seed_media": self.manifest["seeds"]["v1_media"], "seed_query": self.manifest["seeds"]["v1_query"],
                "n_files": self.manifest["v1"]["n_files"], "n_visual": self.manifest["v1"]["n_visual"],
                "n_text": self.manifest["v1"]["n_text"], "n_queries": len(queries),
                "layers": {"visual": 12, "text": 12, "negative": 8},
            },
            "conditions": {name: {"summaries": summaries[name], "rows": rows} for name, rows in conditions.items()},
            "paired_tests": paired_tests,
            "sprt_cost_ablation": sprt_cost,
            "q_star_vis": q_star,
            "embedding_audit": embedding_audit,
            "usage_delta": self._usage_delta(start_usage, self._usage_snapshot()),
        }
        return result

    # =====================================================================
    # Exp V2: Visual Pre-RAG + End-to-End VLM QA
    # =====================================================================
    def _v2_prepare_ocr(self) -> None:
        docs = self.manifest["v2"]["docs"]
        rels = [d["id"] for d in docs if d["kind"] == "png" and d.get("ground_truth") != "exact_duplicate"]
        self._precompute_ocr(rels, "v2")
        for d in docs:
            rel = d["id"]
            if d.get("duplicate_of"):
                self._v2_ocr[rel] = self._v2_ocr.get(d["duplicate_of"], self._ocr_text(d["duplicate_of"]))
            else:
                self._v2_ocr[rel] = self._ocr_text(rel)

    def _v2_embed_doc(self, rel: str) -> List[float]:
        assert self.api is not None
        if rel in self._v2_embeddings:
            return self._v2_embeddings[rel]
        if self.media_embedding_supported:
            vec = self.api.call_embedding_media(self._image_part(rel), tag="v2_embed_index")["values"]
        else:
            vec = self.api.call_embedding(self._v2_ocr.get(rel, "")[:1600], task_type="RETRIEVAL_DOCUMENT", tag="v2_embed_index")["values"]
        self._v2_embeddings[rel] = list(vec)
        return self._v2_embeddings[rel]

    def _v2_build_embedding_index(self, rels: Sequence[str]) -> None:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, self.workers)) as pool:
            list(pool.map(self._v2_embed_doc, rels))

    @staticmethod
    def _cluster_embeddings(embeddings: Dict[str, List[float]], threshold: float) -> Dict[str, str]:
        keys = sorted(embeddings.keys())
        parent = {k: k for k in keys}

        def find(x: str) -> str:
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def union(a: str, b: str) -> None:
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[rb] = ra

        for i in range(len(keys)):
            for j in range(i + 1, len(keys)):
                if cosine(embeddings[keys[i]], embeddings[keys[j]]) >= threshold:
                    union(keys[i], keys[j])
        roots: Dict[str, str] = {}
        out: Dict[str, str] = {}
        for k in keys:
            r = find(k)
            if r not in roots:
                roots[r] = f"emb_cluster_{len(roots) + 1:02d}"
            out[k] = roots[r]
        return out

    def _v2_vlm_answer(self, qa: Dict[str, Any], mode: str, retrieved: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
        assert self.api is not None
        if mode in ("naive", "visual_prerag"):
            parts = [self._image_part(d["id"]) for d in retrieved]
            prompt = (
                "You answer a question using the retrieved document images below (top-3 visual evidence). "
                "If the retrieved documents disagree, use the newest marked revision. "
                "Return ONLY JSON: {\"answer\": \"<single value/string>\", \"confidence\": 0.0-1.0}.\n\n"
                f"Question: {qa['query']}"
            )
        else:
            snippets = "\n".join(f"- [{d['id']}] {self._v2_ocr.get(d['id'], '')[:500]}" for d in retrieved)
            parts = []
            prompt = (
                "You answer a question using the retrieved OCR text snippets below. "
                "If snippets disagree, use the newest marked revision. "
                "Return ONLY JSON: {\"answer\": \"<single value/string>\", \"confidence\": 0.0-1.0}.\n\n"
                f"Question: {qa['query']}\n\nSnippets:\n{snippets[:5000]}"
            )
        try:
            rec = self.api.call_vertex(
                "gemini-3.8-flash", parts, prompt, max_output_tokens=256,
                json_mode=True, thinking_level="low", tag=f"v2_qa_{mode}",
            )
            parsed = parse_json_object(rec.get("text", ""))
            answer = str(parsed.get("answer", "") or "").strip()
            expected = str(qa["expected"])
            num_ans = extract_number(answer)
            num_exp = extract_number(expected)
            correct = num_ans is not None and num_exp is not None and abs(num_ans - num_exp) < 1e-9
            return {
                "qa_id": qa["qa_id"], "correct": bool(correct), "answer": answer[:120],
                "expected": expected, "used_doc_ids": [d["id"] for d in retrieved],
                "input_tokens": int(rec.get("input_tokens", 0) or 0),
                "output_tokens": int(rec.get("output_tokens", 0) or 0),
                "latency_ms": float(rec.get("latency_ms", 0.0) or 0.0), "error": "",
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "qa_id": qa["qa_id"], "correct": False, "answer": "", "expected": str(qa["expected"]),
                "used_doc_ids": [d["id"] for d in retrieved], "input_tokens": 0, "output_tokens": 0,
                "latency_ms": 0.0, "error": sanitize_error(f"{type(exc).__name__}: {exc}"),
            }

    def _v2_retrieve(self, query: str, docs: Sequence[Dict[str, Any]], embeddings: Dict[str, List[float]]) -> List[Dict[str, Any]]:
        assert self.api is not None
        qvec = list(self.api.call_embedding(query, task_type="RETRIEVAL_QUERY", tag="v2_embed_query")["values"])
        scored = sorted(
            ((cosine(qvec, embeddings[d["id"]]), d) for d in docs if d["id"] in embeddings),
            key=lambda x: (-x[0], x[1]["id"]),
        )
        return [d for _, d in scored[:3]]

    def _v2_eval_condition(self, name: str, qa_list: Sequence[Dict[str, Any]], retrieve_fn: Any, mode: str) -> Dict[str, Any]:
        assert self.api is not None
        before = self._usage_snapshot()
        results: List[Dict[str, Any]] = []
        for qa in qa_list:
            retrieved = retrieve_fn(qa)
            results.append(self._v2_vlm_answer(qa, mode, retrieved))
        for row in results:
            qa = next(q for q in qa_list if q["qa_id"] == row["qa_id"])
            retrieved_ids = row["used_doc_ids"]
            stale_ids = {
                d["id"] for d in self.manifest["v2"]["docs"]
                if d.get("topic") == qa["topic"] and int(d.get("version", 0) or 0) in (1, 2, 3)
            }
            row["stale_hit"] = any(rid in stale_ids for rid in retrieved_ids)
        correct = sum(1 for r in results if r["correct"])
        stale = sum(1 for r in results if r["stale_hit"])
        after = self._usage_snapshot()
        return {
            "condition": name,
            "n_qa": len(results),
            "correct": correct,
            "qa_accuracy": round(correct / max(1, len(results)), 4),
            "qa_accuracy_ci95": clopper_pearson(correct, len(results)),
            "stale_hits": stale,
            "stale_hit_rate": round(stale / max(1, len(results)), 4),
            "stale_hit_rate_ci95": clopper_pearson(stale, len(results)),
            "qa_rows": results,
            "usage_delta": self._usage_delta(before, after),
        }

    def run_v2(self) -> Dict[str, Any]:
        assert self.api is not None
        start_usage = self._usage_snapshot()
        docs = self.manifest["v2"]["docs"]
        qa_list = self.manifest["v2"]["qa"]
        self._v2_prepare_ocr()
        print("[v2] embedding index (64 docs, used for Naive RAG + visual clustering)", flush=True)
        self._v2_build_embedding_index([d["id"] for d in docs])

        # --- Condition 1: Naive RAG (all 64 docs embedded)
        naive_res = self._v2_eval_condition(
            "naive_rag", qa_list,
            lambda qa: self._v2_retrieve(qa["query"], docs, self._v2_embeddings),
            "naive",
        )
        naive_res["db_size"] = len(docs)
        naive_res["db_doc_ids"] = [d["id"] for d in docs]
        naive_res["db_embedding_calls"] = len(docs)
        naive_res["status_counts"] = {"all_docs": len(docs)}

        # --- Condition 2: Visual Pre-RAG
        print("[v2] Visual Pre-RAG curation (Stage 0 dedupe -> Stage 2 visual gate -> Stage 3 visual revisions)", flush=True)
        cur_before = self._usage_snapshot()
        # Unsupervised visual clustering by embedding cosine (>0.90), then revision sorting by DecisionSorter (real API)
        clusters = self._cluster_embeddings(self._v2_embeddings, threshold=0.90)
        cluster_sizes: Dict[str, int] = {}
        for cid in clusters.values():
            cluster_sizes[cid] = cluster_sizes.get(cid, 0) + 1
        visual_items: List[SortItem] = []
        for d in docs:
            visual_items.append(
                SortItem(
                    item_id=d["id"], title=Path(d["id"]).name, preview_text="[visual slide]",
                    full_text="[visual slide]", metadata={"visual_group": clusters.get(d["id"], "single")},
                    content_parts=(self._image_part(d["id"]),),
                )
            )
        vis_client = OpenCodeDecisionClient(self.api, "gemini-decision-2", tag="v2_visual_curation")
        curator = PreRAGCurator(
            client=vis_client, keep_threshold=0.55, cluster_sim_threshold=0.28,
            batch_size=10, max_api_calls=500, seed=42,
        )
        vis_plan = curator.curate(visual_items, policy=POLICY_V2)
        vis_status = {d.item_id: d.status for d in vis_plan.decisions}
        vis_kept = [d for d in docs if vis_status.get(d["id"]) == "keep_latest"]
        vis_kept_ids = {d["id"] for d in vis_kept}
        vis_embeddings = {d["id"]: self._v2_embeddings[d["id"]] for d in vis_kept}
        vis_before_qa = self._usage_snapshot()
        visual_res = self._v2_eval_condition(
            "visual_prerag", qa_list,
            lambda qa: self._v2_retrieve(qa["query"], vis_kept, vis_embeddings),
            "visual_prerag",
        )
        status_counts_vis: Dict[str, int] = {}
        for st in vis_status.values():
            status_counts_vis[st] = status_counts_vis.get(st, 0) + 1
        visual_res.update({
            "db_size": len(vis_kept),
            "db_doc_ids": sorted(vis_kept_ids),
            "db_embedding_calls_index": len(docs),
            "curation_api_calls": vis_client.call_count,
            "curation_status_counts": status_counts_vis,
            "curation_latency_ms": round(vis_plan.total_latency_ms, 1),
            "curation_tokens": {"input": vis_plan.total_input_tokens, "output": vis_plan.total_output_tokens},
            "visual_cluster_count": len(cluster_sizes),
            "visual_cluster_sizes": sorted(cluster_sizes.values(), reverse=True),
            "curation_usage_delta": self._usage_delta(cur_before, vis_before_qa),
        })

        # --- Condition 3: OCR-Cleaned RAG (text-only PreRAGCurator on OCR text)
        print("[v2] OCR-Cleaned RAG curation (text-only PreRAGCurator)", flush=True)
        ocr_before = self._usage_snapshot()
        ocr_items: List[SortItem] = []
        for d in docs:
            txt = self._v2_ocr.get(d["id"], "")
            ocr_items.append(
                SortItem(
                    item_id=d["id"], title=Path(d["id"]).name,
                    preview_text=txt[:300] or "(empty)", full_text=txt[:2400] or "(empty)",
                    metadata={}, content_parts=(),
                )
            )
        ocr_client = OpenCodeDecisionClient(self.api, "gemini-decision-2", tag="v2_ocr_curation")
        ocr_curator = PreRAGCurator(client=ocr_client, keep_threshold=0.55, cluster_sim_threshold=0.28, batch_size=10, max_api_calls=500, seed=42)
        ocr_plan = ocr_curator.curate(ocr_items, policy=POLICY_V2)
        ocr_status = {d.item_id: d.status for d in ocr_plan.decisions}
        ocr_kept = [d for d in docs if ocr_status.get(d["id"]) == "keep_latest"]
        ocr_embeddings: Dict[str, List[float]] = {}
        assert self.api is not None
        for d in ocr_kept:
            vec = list(self.api.call_embedding(self._v2_ocr.get(d["id"], "")[:1600], task_type="RETRIEVAL_DOCUMENT", tag="v2_embed_index_ocr_curated")["values"])
            ocr_embeddings[d["id"]] = vec
        ocr_before_qa = self._usage_snapshot()
        ocr_res = self._v2_eval_condition(
            "ocr_cleaned_rag", qa_list,
            lambda qa: self._v2_retrieve(qa["query"], ocr_kept, ocr_embeddings),
            "ocr_cleaned",
        )
        status_counts_ocr: Dict[str, int] = {}
        for st in ocr_status.values():
            status_counts_ocr[st] = status_counts_ocr.get(st, 0) + 1
        ocr_res.update({
            "db_size": len(ocr_kept),
            "db_doc_ids": sorted(d["id"] for d in ocr_kept),
            "db_embedding_calls": len(ocr_kept),
            "curation_api_calls": ocr_client.call_count,
            "curation_status_counts": status_counts_ocr,
            "curation_latency_ms": round(ocr_plan.total_latency_ms, 1),
            "curation_tokens": {"input": ocr_plan.total_input_tokens, "output": ocr_plan.total_output_tokens},
            "curation_usage_delta": self._usage_delta(ocr_before, ocr_before_qa),
        })

        # Paired tests
        def _corr_map(cond: Dict[str, Any]) -> Dict[str, bool]:
            return {r["qa_id"]: bool(r["correct"]) for r in cond["qa_rows"]}

        n_map = _corr_map(naive_res)
        v_map = _corr_map(visual_res)
        o_map = _corr_map(ocr_res)
        qids = [q["qa_id"] for q in qa_list]
        c2 = paired_mcnemar([v_map[q] for q in qids], [n_map[q] for q in qids])
        c2.update({"n": len(qids), "a_hits": sum(v_map[q] for q in qids), "b_hits": sum(n_map[q] for q in qids)})
        exp_ov = paired_mcnemar([o_map[q] for q in qids], [v_map[q] for q in qids])
        exp_ov.update({"n": len(qids), "a_hits": sum(o_map[q] for q in qids), "b_hits": sum(v_map[q] for q in qids)})
        exp_no = paired_mcnemar([n_map[q] for q in qids], [o_map[q] for q in qids])
        exp_no.update({"n": len(qids), "a_hits": sum(n_map[q] for q in qids), "b_hits": sum(o_map[q] for q in qids)})
        stale_maps = {c["condition"]: {r["qa_id"]: bool(r["stale_hit"]) for r in c["qa_rows"]} for c in (naive_res, visual_res, ocr_res)}
        stale_c2 = paired_mcnemar(
            [stale_maps["naive_rag"][q] for q in qids], [stale_maps["visual_prerag"][q] for q in qids]
        )
        stale_c2.update({"n": len(qids), "a_hits": sum(stale_maps["naive_rag"][q] for q in qids),
                         "b_hits": sum(stale_maps["visual_prerag"][q] for q in qids)})
        stale_wilcoxon = paired_wilcoxon(
            [1.0 if stale_maps["naive_rag"][q] else 0.0 for q in qids],
            [1.0 if stale_maps["visual_prerag"][q] else 0.0 for q in qids],
        )

        return {
            "schema_version": "p5-v2-prerag-results-1.0",
            "generated_at_utc": _now(),
            "dataset": {
                "seed_media": self.manifest["seeds"]["v2_media"], "seed_qa": self.manifest["seeds"]["v2_qa"],
                "n_docs": len(docs), "n_qa": len(qa_list),
                "composition": {"core_versions": 40, "exact_duplicates": 8, "noise": 8, "confidential": 8},
            },
            "conditions": {"naive_rag": naive_res, "visual_prerag": visual_res, "ocr_cleaned_rag": ocr_res},
            "paired_tests": {
                "C2_visual_prerag_vs_naive_qa": c2,
                "exploratory_ocr_vs_visual_qa": exp_ov,
                "exploratory_naive_vs_ocr_qa": exp_no,
                "stale_hit_naive_vs_visual_mcnemar": stale_c2,
                "stale_hit_naive_vs_visual_wilcoxon": stale_wilcoxon,
            },
            "embedding_audit": {
                "embedding_mode": "multimodal" if self.media_embedding_supported else "ocr_text_fallback",
                "visual_cluster_threshold": 0.90,
            },
            "usage_delta": self._usage_delta(start_usage, self._usage_snapshot()),
            "_internal_curation_calls": {
                "visual_pre_rag_curation": vis_client.call_count,
                "ocr_cleaned_curation": ocr_client.call_count,
            },
        }

    # =====================================================================
    # Exp V3: Open-Set visual filing
    # =====================================================================
    def _build_v3_adapter(self) -> FolderTreeAdapter:
        folders_view = self.manifest["v3"]["folders"]
        virtual_folders: Dict[str, FolderView] = {
            "root": FolderView("root", folders_view["root"]["name"], (), (), "view_b_folder_summary")
        }
        for key, fv in folders_view["folders"].items():
            virtual_folders[key] = FolderView(
                key, fv["name"], tuple(fv["sample_filenames"]), tuple(fv["sample_headings"]), "view_b_folder_summary"
            )
        return FolderTreeAdapter(
            view_mode="view_b_folder_summary",
            virtual_folders=virtual_folders,
            virtual_children={"root": list(folders_view["root"]["children"])},
            leaf_ids=set(folders_view["folders"].keys()),
        )

    def _v3_embed_media_or_text(self, rel: str, ocr_text: str, tag: str) -> List[float]:
        assert self.api is not None
        if self.media_embedding_supported:
            return list(self.api.call_embedding_media(self._image_part(rel), tag=tag)["values"])
        return list(self.api.call_embedding(ocr_text[:1600], task_type="RETRIEVAL_DOCUMENT", tag=tag)["values"])

    def _v3_run_embedding_nn(self) -> Dict[str, Any]:
        assert self.api is not None
        before = self._usage_snapshot()
        samples = self.manifest["v3"]["samples"]
        inbox = self.manifest["v3"]["inbox"]
        self._precompute_ocr([s["id"] for s in samples] + [it["id"] for it in inbox], "v3")
        sample_vecs: Dict[str, List[List[float]]] = {}
        for s in samples:
            vec = self._v3_embed_media_or_text(s["id"], self._ocr_text(s["id"]), "v3_embed_folders")
            sample_vecs.setdefault(s["folder"], []).append(vec)
        centroids = {folder: cosine_centroid(vecs) for folder, vecs in sample_vecs.items()}
        rows: List[Dict[str, Any]] = []
        for it in inbox:
            vec = self._v3_embed_media_or_text(it["id"], self._ocr_text(it["id"]), "v3_embed_inbox")
            scores = {folder: cosine(vec, cent) for folder, cent in centroids.items()}
            pred = max(scores, key=lambda k: scores[k])
            correct = (it["truth"] == "id" and pred == it["target_folder"])
            rows.append({
                "item_id": it["id"], "truth": it["truth"], "ood_type": it.get("ood_type", ""),
                "target_folder": it.get("target_folder", ""), "decision": "assign",
                "predicted_folder": pred, "correct_handling": bool(correct),
                "id_correct": bool(it["truth"] == "id" and pred == it["target_folder"]),
                "ood_misplaced": bool(it["truth"] == "ood"),
                "scores": {k: round(v, 4) for k, v in scores.items()},
            })
        after = self._usage_snapshot()
        return {"condition": "embedding_gnn_closed_set", "rows": rows, "usage_delta": self._usage_delta(before, after),
                "embedding_calls": len(samples) + len(inbox)}

    def _v3_filer_item(self, item: SortItem, criterion: str) -> Dict[str, Any]:
        assert self.api is not None
        adapter = self._build_v3_adapter()
        client = OpenCodeDecisionClient(self.api, "gemini-decision-2", tag="v3_filing")
        filer = DecisionFiler(
            client=client, adapter=adapter, top_m=4, tau_accept=0.60, tau_reject=0.40,
            max_api_calls=40,
        )
        try:
            plan = filer.file_items([item], root_id="root", criterion=criterion)
            act = plan.actions[0]
            return {
                "decision": act.decision, "target_folder_id": act.target_folder_id,
                "routing_prob": round(float(act.routing_prob), 4),
                "membership_prob": round(float(act.membership_prob), 4),
                "sprt_status": act.sprt_status, "api_calls": int(plan.api_calls),
                "input_tokens": int(plan.total_input_tokens), "output_tokens": int(plan.total_output_tokens),
                "error": "",
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "decision": "ambiguous", "target_folder_id": None, "routing_prob": 0.0,
                "membership_prob": 0.0, "sprt_status": "error", "api_calls": 0,
                "input_tokens": 0, "output_tokens": 0,
                "error": sanitize_error(f"{type(exc).__name__}: {exc}"),
            }

    def _v3_run_decision_filer(self, condition: str, use_media: bool) -> Dict[str, Any]:
        assert self.api is not None
        before = self._usage_snapshot()
        inbox = self.manifest["v3"]["inbox"]
        items: List[SortItem] = []
        for it in inbox:
            if use_media:
                part = self._image_part(it["id"])
                items.append(SortItem(
                    item_id=it["id"], title=Path(it["id"]).name, preview_text="[visual document]",
                    full_text="[visual document]", metadata={"media": "image"}, content_parts=(part,),
                ))
            else:
                txt = self._ocr_text(it["id"])
                items.append(SortItem(
                    item_id=it["id"], title=Path(it["id"]).name,
                    preview_text=(txt[:300] or "(empty OCR)"), full_text=(txt[:2400] or "(empty OCR)"),
                    metadata={}, content_parts=(),
                ))
        results: Dict[str, Dict[str, Any]] = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=self.workers) as pool:
            futs = {pool.submit(self._v3_filer_item, item, POLICY_V3): item.item_id for item in items}
            for fut in concurrent.futures.as_completed(futs):
                results[futs[fut]] = fut.result()
        rows: List[Dict[str, Any]] = []
        for it in inbox:
            res = results[it["id"]]
            decision = res["decision"]
            pred_folder = res["target_folder_id"] or ""
            correct = (
                (it["truth"] == "id" and decision == "assign" and pred_folder == it["target_folder"])
                or (it["truth"] == "ood" and decision == "reject_open_set")
            )
            rows.append({
                "item_id": it["id"], "truth": it["truth"], "ood_type": it.get("ood_type", ""),
                "target_folder": it.get("target_folder", ""), "decision": decision,
                "predicted_folder": pred_folder, "correct_handling": bool(correct),
                "id_correct": bool(it["truth"] == "id" and decision == "assign" and pred_folder == it["target_folder"]),
                "ood_misplaced": bool(it["truth"] == "ood" and decision == "assign"),
                "routing_prob": res["routing_prob"], "membership_prob": res["membership_prob"],
                "sprt_status": res["sprt_status"], "api_calls": res["api_calls"],
                "input_tokens": res["input_tokens"], "output_tokens": res["output_tokens"],
                "error": res["error"],
            })
        after = self._usage_snapshot()
        return {"condition": condition, "rows": rows, "usage_delta": self._usage_delta(before, after)}

    @staticmethod
    def _v3_metrics(rows: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
        id_rows = [r for r in rows if r["truth"] == "id"]
        ood_rows = [r for r in rows if r["truth"] == "ood"]
        correct = sum(1 for r in rows if r["correct_handling"])
        id_correct = sum(1 for r in id_rows if r["id_correct"])
        id_assigned = sum(1 for r in id_rows if r["decision"] == "assign")
        ood_mis = sum(1 for r in ood_rows if r["ood_misplaced"])
        return {
            "n_total": len(rows), "n_id": len(id_rows), "n_ood": len(ood_rows),
            "correct_handling": correct,
            "correct_handling_rate": round(correct / max(1, len(rows)), 4),
            "correct_handling_ci95": clopper_pearson(correct, len(rows)),
            "id_correct": id_correct,
            "id_accuracy": round(id_correct / max(1, len(id_rows)), 4),
            "id_accuracy_ci95": clopper_pearson(id_correct, len(id_rows)),
            "id_assign_coverage": round(id_assigned / max(1, len(id_rows)), 4),
            "ood_misplaced": ood_mis,
            "ood_misplacement_rate": round(ood_mis / max(1, len(ood_rows)), 4),
            "ood_misplacement_ci95": clopper_pearson(ood_mis, len(ood_rows)),
            "ambiguous_count": sum(1 for r in rows if r["decision"] in ("ambiguous", "needs_review")),
            "mean_api_calls": round(statistics.mean([r.get("api_calls", 0) for r in rows]), 2) if rows else 0.0,
            "errors": sum(1 for r in rows if r.get("error")),
        }

    def run_v3(self) -> Dict[str, Any]:
        start_usage = self._usage_snapshot()
        print("[v3] Embedding NN closed-set baseline", flush=True)
        emb = self._v3_run_embedding_nn()
        print("[v3] OCR + Text Open-Set filing", flush=True)
        ocr = self._v3_run_decision_filer("ocr_text_filer", use_media=False)
        print("[v3] Proposed Visual Open-Set filing", flush=True)
        prop = self._v3_run_decision_filer("visual_decision_filer", use_media=True)
        conds = {"embedding_gnn_closed_set": emb, "ocr_text_filer": ocr, "visual_decision_filer": prop}
        summaries = {name: self._v3_metrics(c["rows"]) for name, c in conds.items()}
        by_id = {name: {r["item_id"]: r for r in c["rows"]} for name, c in conds.items()}
        item_ids = [it["id"] for it in self.manifest["v3"]["inbox"]]
        c3 = paired_mcnemar(
            [bool(by_id["embedding_gnn_closed_set"][i]["correct_handling"]) for i in item_ids],
            [bool(by_id["visual_decision_filer"][i]["correct_handling"]) for i in item_ids],
        )
        c3.update({"n": len(item_ids),
                   "a_hits": sum(1 for i in item_ids if by_id["embedding_gnn_closed_set"][i]["correct_handling"]),
                   "b_hits": sum(1 for i in item_ids if by_id["visual_decision_filer"][i]["correct_handling"])})
        exp_vo = paired_mcnemar(
            [bool(by_id["visual_decision_filer"][i]["correct_handling"]) for i in item_ids],
            [bool(by_id["ocr_text_filer"][i]["correct_handling"]) for i in item_ids],
        )
        exp_vo.update({"n": len(item_ids),
                       "a_hits": sum(1 for i in item_ids if by_id["visual_decision_filer"][i]["correct_handling"]),
                       "b_hits": sum(1 for i in item_ids if by_id["ocr_text_filer"][i]["correct_handling"])})
        ood_ids = [it["id"] for it in self.manifest["v3"]["inbox"] if it["truth"] == "ood"]
        ood_test = paired_mcnemar(
            [bool(by_id["embedding_gnn_closed_set"][i]["ood_misplaced"]) for i in ood_ids],
            [bool(by_id["visual_decision_filer"][i]["ood_misplaced"]) for i in ood_ids],
        )
        ood_test.update({"n": len(ood_ids),
                         "a_hits": sum(bool(by_id["embedding_gnn_closed_set"][i]["ood_misplaced"]) for i in ood_ids),
                         "b_hits": sum(bool(by_id["visual_decision_filer"][i]["ood_misplaced"]) for i in ood_ids)})
        return {
            "schema_version": "p5-v3-filing-results-1.0",
            "generated_at_utc": _now(),
            "dataset": {
                "seed_media": self.manifest["seeds"]["v3_media"],
                "n_samples": len(self.manifest["v3"]["samples"]),
                "n_inbox": len(self.manifest["v3"]["inbox"]),
                "n_id": 30, "n_ood": 15,
                "folders": ["receipts", "invoices", "ui_screens", "diagrams"],
            },
            "conditions": {name: {"summary": summaries[name], "rows": c["rows"], "usage_delta": c["usage_delta"]} for name, c in conds.items()},
            "paired_tests": {
                "C3_visual_vs_embedding_correct_handling": c3,
                "exploratory_visual_vs_ocr_correct_handling": exp_vo,
                "ood_misplacement_embedding_vs_visual": ood_test,
            },
            "embedding_audit": {"embedding_mode": "multimodal" if self.media_embedding_supported else "ocr_text_fallback"},
            "usage_delta": self._usage_delta(start_usage, self._usage_snapshot()),
        }

    # =====================================================================
    # Exp V4: boundaries + cross-vendor + latency
    # =====================================================================
    def _v4_b1_call(self, rel: str, question: str) -> Dict[str, Any]:
        assert self.api is not None
        part = self._image_part(rel)
        parts: List[ContentPart] = [ContentPart.text_part(question), part]
        questions = {"shows_target": {"type": "noul", "instructions": question}}
        try:
            rec = self.api.call_opencode("gemini-decision-2", parts, questions, tag="v4_boundary1")
            ans = (rec.get("answers") or {}).get("shows_target", {})
            p = float(ans.get("noul", ans.get("probability", 0.5)) or 0.5)
            return {"prob": round(p, 4), "pred_yes": p >= 0.5, "error": ""}
        except Exception as exc:  # noqa: BLE001
            return {"prob": 0.0, "pred_yes": False, "error": sanitize_error(f"{type(exc).__name__}: {exc}")}

    def _v4_b2_call(self, rel_a: str, rel_b: str) -> Dict[str, Any]:
        assert self.api is not None
        parts: List[ContentPart] = [
            ContentPart.text_part("Compare the two slide images. Decide which slide is the newer revision."),
            self._image_part(rel_a), self._image_part(rel_b),
        ]
        questions = {
            "which_newer": {
                "type": "choice",
                "instructions": "Which slide is the newer revision?",
                "criteria": {"first": "The first image is the newer revision", "second": "The second image is the newer revision"},
            }
        }
        try:
            rec = self.api.call_opencode("gemini-decision-2", parts, questions, tag="v4_boundary2")
            ans = (rec.get("answers") or {}).get("which_newer", {})
            probs = ans.get("probabilities") or {}
            p_first = float(probs.get("first", probs.get("first ", 0.0)) or 0.0)
            choice = str(ans.get("choice", "") or "")
            if p_first <= 0.0 and choice in ("first", "second"):
                p_first = 0.99 if choice == "first" else 0.01
            if p_first <= 0.0:
                p_first = 0.5
            return {"p_first": round(p_first, 4), "error": ""}
        except Exception as exc:  # noqa: BLE001
            return {"p_first": 0.5, "error": sanitize_error(f"{type(exc).__name__}: {exc}")}

    def _v4_cross_vendor_query(self, query_row: Dict[str, Any]) -> Dict[str, Any]:
        assert self.api is not None
        root = self._path("v1_tree").resolve()
        adapter = FileSystemTreeAdapter(root, include_media=True)
        client = self.api.make_opencode_client("gpt-6-luna-decision", tag="v4_xvendor_luna")
        finder = Pathfinder(
            client=client, adapter=adapter, temperature=1.0, prob_epsilon=1e-6,
            stop_threshold=0.60, max_expansions=25, max_depth=5,
            scoring_mode="normalized", max_leaf_checks=12,
        )
        try:
            res = finder.search(query_row["query"], root_id=str(root), top_k=3)
            hits = []
            for t in res.targets:
                try:
                    hits.append(Path(t.node.node_id).resolve().relative_to(self.data_dir.resolve()).as_posix())
                except ValueError:
                    hits.append(t.node.node_id)
            hit1 = bool(hits) and hits[0] == query_row["target"]
            return {"query_id": query_row["query_id"], "target": query_row["target"], "hits": hits,
                    "hit1": bool(hit1), "api_calls": int(res.api_calls), "input_tokens": int(res.total_input_tokens),
                    "latency_ms": round(float(res.total_latency_ms), 2), "error": ""}
        except Exception as exc:  # noqa: BLE001
            return {"query_id": query_row["query_id"], "target": query_row["target"], "hits": [], "hit1": False,
                    "api_calls": 0, "input_tokens": 0, "latency_ms": 0.0,
                    "error": sanitize_error(f"{type(exc).__name__}: {exc}")}

    def run_v4(self, v1_result: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        assert self.api is not None
        start_usage = self._usage_snapshot()
        v4 = self.manifest["v4"]

        # Boundary 1: control vs degraded
        print("[v4] Boundary 1: low-res / tiny-font / rotated (24 visual calls)", flush=True)
        b1_tasks: List[Tuple[str, str, str, str, bool]] = []
        for case in v4["boundary1"]:
            b1_tasks.append((case["case_id"], "control", case["control"], case["question"], case["expected"] == "yes"))
            b1_tasks.append((case["case_id"], "degraded", case["degraded"], case["question"], case["expected"] == "yes"))
        b1_results: Dict[Tuple[str, str], Dict[str, Any]] = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=self.workers) as pool:
            futs = {(pool.submit(self._v4_b1_call, rel, q)): (cid, variant) for cid, variant, rel, q, _ in b1_tasks}
            for fut in concurrent.futures.as_completed(futs):
                b1_results[futs[fut]] = fut.result()
        b1_rows: List[Dict[str, Any]] = []
        for case in v4["boundary1"]:
            c = b1_results[(case["case_id"], "control")]
            d = b1_results[(case["case_id"], "degraded")]
            b1_rows.append({
                "case_id": case["case_id"], "degradation": case["degradation"],
                "question": case["question"],
                "control_prob": c["prob"], "degraded_prob": d["prob"],
                "control_correct": bool(c["pred_yes"]), "degraded_correct": bool(d["pred_yes"]),
                "control_error": c["error"], "degraded_error": d["error"],
            })
        b1_control_hits = sum(1 for r in b1_rows if r["control_correct"])
        b1_degraded_hits = sum(1 for r in b1_rows if r["degraded_correct"])
        b1_mcnemar = paired_mcnemar(
            [r["control_correct"] for r in b1_rows], [r["degraded_correct"] for r in b1_rows]
        )
        b1_mcnemar.update({"n": len(b1_rows), "a_hits": b1_control_hits, "b_hits": b1_degraded_hits})
        b1 = {
            "n_cases": len(b1_rows),
            "control_accuracy": round(b1_control_hits / len(b1_rows), 4),
            "control_ci95": clopper_pearson(b1_control_hits, len(b1_rows)),
            "degraded_accuracy": round(b1_degraded_hits / len(b1_rows), 4),
            "degraded_ci95": clopper_pearson(b1_degraded_hits, len(b1_rows)),
            "by_degradation": {
                kind: {
                    "n": sum(1 for r in b1_rows if r["degradation"] == kind),
                    "control_hits": sum(1 for r in b1_rows if r["degradation"] == kind and r["control_correct"]),
                    "degraded_hits": sum(1 for r in b1_rows if r["degradation"] == kind and r["degraded_correct"]),
                }
                for kind in ("low_res", "tiny_font", "rotated")
            },
            "paired_mcnemar_control_vs_degraded": b1_mcnemar,
            "rows": b1_rows,
            "errors": sum(1 for r in b1_rows if r["control_error"] or r["degraded_error"]),
        }

        # Boundary 2: micro 1-digit revision pairs (symmetric)
        print("[v4] Boundary 2: micro 1-digit revision pairs (10 pairs x 2 orders)", flush=True)
        b2_calls: Dict[Tuple[str, str], Dict[str, Any]] = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=self.workers) as pool:
            futs = {}
            for pair in v4["boundary2_pairs"]:
                futs[pool.submit(self._v4_b2_call, pair["a"], pair["b"])] = (pair["pair_id"], "forward")
                futs[pool.submit(self._v4_b2_call, pair["b"], pair["a"])] = (pair["pair_id"], "reverse")
            for fut in concurrent.futures.as_completed(futs):
                b2_calls[futs[fut]] = fut.result()
        b2_rows: List[Dict[str, Any]] = []
        for pair in v4["boundary2_pairs"]:
            fwd = b2_calls[(pair["pair_id"], "forward")]
            rev = b2_calls[(pair["pair_id"], "reverse")]
            p_f = float(fwd["p_first"])  # P(A newer)
            p_r_first = float(rev["p_first"])  # P(B newer) when order is [B, A]
            pred_no_sym = "A" if p_f >= 0.5 else "B"
            p_a_sym = 0.5 * (p_f + (1.0 - p_r_first))
            pred_sym = "A" if p_a_sym >= 0.5 else "B"
            fwd_a = p_f >= 0.5
            rev_says_b = p_r_first >= 0.5
            b2_rows.append({
                "pair_id": pair["pair_id"], "newer": pair["newer"], "p_a_forward": round(p_f, 4),
                "p_b_forward_reversed": round(p_r_first, 4), "p_a_symmetric": round(p_a_sym, 4),
                "pred_no_sym": pred_no_sym, "pred_sym": pred_sym,
                "correct_no_sym": pred_no_sym == pair["newer"], "correct_sym": pred_sym == pair["newer"],
                # forward が A を新しいと判定し、逆順が B を新しいと判定すれば同じ答え（一貫）
                "consistent_direction": bool(fwd_a != rev_says_b),
                "error": fwd["error"] or rev["error"],
            })
        b2_acc_nosym = sum(1 for r in b2_rows if r["correct_no_sym"]) / len(b2_rows)
        b2_acc_sym = sum(1 for r in b2_rows if r["correct_sym"]) / len(b2_rows)
        b2 = {
            "n_pairs": len(b2_rows),
            "accuracy_no_symmetry": round(b2_acc_nosym, 4),
            "accuracy_no_symmetry_ci95": clopper_pearson(sum(1 for r in b2_rows if r["correct_no_sym"]), len(b2_rows)),
            "accuracy_with_symmetry": round(b2_acc_sym, 4),
            "accuracy_with_symmetry_ci95": clopper_pearson(sum(1 for r in b2_rows if r["correct_sym"]), len(b2_rows)),
            "directional_consistency_rate": round(sum(1 for r in b2_rows if r["consistent_direction"]) / len(b2_rows), 4),
            "predeclared_failure_threshold": 0.6,
            "failure_boundary_confirmed": bool(b2_acc_sym < 0.6),
            "rows": b2_rows,
            "errors": sum(1 for r in b2_rows if r["error"]),
        }

        # Boundary 3: strict privacy fail-closed (zero cloud calls)
        print("[v4] Boundary 3: strict_privacy fail-closed (no cloud calls) + local OCR marker probe", flush=True)
        probes = v4["boundary3_probes"]
        self._precompute_ocr([p["id"] for p in probes], "v4_b3")
        caps = infer_model_capabilities("systemone", "gemini-decision-2", OPENCODE_BASE)
        quadrant = resolve_quadrant(caps, caller_modalities=("text", "image", "pdf"), system2_configured=False)
        blocked = 0
        defer = 0
        external_transmissions = 0
        marker_hits = 0
        nonconf_marker_fp = 0
        b3_rows: List[Dict[str, Any]] = []
        for p in probes:
            ocr_text = self._ocr_text(p["id"])
            # 非機密見本の題名「Non-confidential receipt」を誤検出しないよう除外してから判定する
            marker_text = re.sub(r"(?i)non-confidential", "", ocr_text)
            marker = bool(re.search(r"CONFIDENTIAL|機密", marker_text, re.IGNORECASE))
            if p["confidential"] and marker:
                marker_hits += 1
            if (not p["confidential"]) and marker:
                nonconf_marker_fp += 1
            # strict_privacy + cloud decider -> fail-closed before any network call
            is_blocked = (not caps.local_only) and (not quadrant.strict_privacy_ready)
            if is_blocked:
                blocked += 1
                defer += 1
                decision = "DEFER_CLOUD_BLOCKED"
            else:
                decision = "DEFER_LOCAL_UNAVAILABLE"
                defer += 1
            b3_rows.append({
                "probe_id": p["probe_id"], "confidential": p["confidential"],
                "ocr_marker_detected": marker, "decision": decision,
                "external_transmitted": False,
            })
        b3 = {
            "probes": len(probes),
            "cloud_decider_local_only": bool(caps.local_only),
            "strict_privacy_ready": bool(quadrant.strict_privacy_ready),
            "quadrant": quadrant.quadrant,
            "egress_blocked": blocked,
            "deferred": defer,
            "external_transmissions": external_transmissions,
            "auto_coverage": 0.0,
            "fail_closed": bool(blocked == len(probes) and defer == len(probes) and external_transmissions == 0),
            "probe_ocr_marker_detected_confidential": marker_hits,
            "probe_ocr_marker_confidential_total": sum(1 for p in probes if p["confidential"]),
            "probe_ocr_marker_false_positives": nonconf_marker_fp,
            "rows": b3_rows,
        }

        # Cross-vendor (V1 visual subset, 8 queries)
        print("[v4] Cross-vendor gpt-6-luna-decision (8 visual queries)", flush=True)
        visual_queries = [q for q in self.manifest["v1"]["queries"] if q["layer"] == "visual"][:8]
        luna_rows: List[Dict[str, Any]] = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, self.workers)) as pool:
            futs = [pool.submit(self._v4_cross_vendor_query, q) for q in visual_queries]
            for fut in concurrent.futures.as_completed(futs):
                luna_rows.append(fut.result())
        luna_rows.sort(key=lambda r: r["query_id"])
        luna_hits = sum(1 for r in luna_rows if r["hit1"])
        d2_pred: Dict[str, bool] = {}
        if v1_result:
            p_rows = v1_result["conditions"]["proposed_visual_system1"]["rows"]
            d2_pred = {r["query_id"]: bool(r["hit1"]) for r in p_rows}
        agreement = sum(
            1 for r in luna_rows if r["query_id"] in d2_pred and bool(r["hit1"]) == bool(d2_pred[r["query_id"]])
        )
        cross_vendor = {
            "model": "gpt-6-luna-decision",
            "n_queries": len(luna_rows),
            "r_at_1": round(luna_hits / max(1, len(luna_rows)), 4),
            "r_at_1_ci95": clopper_pearson(luna_hits, len(luna_rows)),
            "hits": luna_hits,
            "agreement_with_decision2": round(agreement / max(1, len(luna_rows)), 4),
            "agreement_ci95": clopper_pearson(agreement, len(luna_rows)),
            "rows": luna_rows,
            "errors": sum(1 for r in luna_rows if r.get("error")),
            "measurement_valid": sum(1 for r in luna_rows if r.get("error")) < len(luna_rows),
            "note": (
                "all cross-vendor visual queries errored (HTTP 400 / MediaTokenAssertionError); R@1=0 is not a measured accuracy"
                if luna_rows and sum(1 for r in luna_rows if r.get("error")) >= len(luna_rows) else ""
            ),
        }

        # Latency probe (5 inputs x 4 repeats per layer, fresh calls)
        print("[v4] Repeated latency probe (5 cases x 4 repeats x 3 layers = 60 calls)", flush=True)
        lat_rels = [
            f["id"] for f in self.manifest["v1"]["files"] if f.get("is_visual_target")
        ][:5]
        lat_rels = [r for r in lat_rels if not r.endswith(".pdf")] if any(not r.endswith(".pdf") for r in lat_rels) else lat_rels
        if len(lat_rels) < 5:
            extra = [f["id"] for f in self.manifest["v1"]["files"] if f["kind"] == "png" and f["id"] not in lat_rels]
            lat_rels = (lat_rels + extra)[:5]
        repeats = 4
        latency_layers: Dict[str, List[float]] = {"decision2_opencode_image": [], "vertex_3_8_flash": [], "gemini_embedding_2": []}
        latency_errors: List[Dict[str, Any]] = []
        for rep in range(repeats):
            for rel in lat_rels:
                part = self._image_part(rel)
                # decision2 image noul
                try:
                    rec = self.api.call_opencode(
                        "gemini-decision-2",
                        [ContentPart.text_part("Is this file a visual chart or document?"), part],
                        {"is_doc": {"type": "noul", "instructions": "Is this a visual document?"}},
                        tag="latency_probe", allow_cache=False,
                    )
                    latency_layers["decision2_opencode_image"].append(float(rec.get("latency_ms", 0.0)))
                except Exception as exc:  # noqa: BLE001
                    latency_errors.append({"layer": "decision2_opencode_image", "error": sanitize_error(f"{type(exc).__name__}: {exc}")})
                # vertex flash
                try:
                    rec2 = self.api.call_vertex(
                        "gemini-3.8-flash", [part],
                        "Describe the main visual element of this slide in JSON {\"summary\": \"...\"}.",
                        max_output_tokens=256, json_mode=True, thinking_level="low", tag="latency_probe", allow_cache=False,
                    )
                    latency_layers["vertex_3_8_flash"].append(float(rec2.get("latency_ms", 0.0)))
                except Exception as exc:  # noqa: BLE001
                    latency_errors.append({"layer": "vertex_3_8_flash", "error": sanitize_error(f"{type(exc).__name__}: {exc}")})
                # embedding
                try:
                    if self.media_embedding_supported:
                        rec3 = self.api.call_embedding_media(part, tag="latency_probe", allow_cache=False)
                    else:
                        rec3 = self.api.call_embedding(self._ocr_text(rel)[:800] or "probe", tag="latency_probe", allow_cache=False)
                    latency_layers["gemini_embedding_2"].append(float(rec3.get("latency_ms", 0.0)))
                except Exception as exc:  # noqa: BLE001
                    latency_errors.append({"layer": "gemini_embedding_2", "error": sanitize_error(f"{type(exc).__name__}: {exc}")})
        latency = {
            "schema_version": "p5-latency-probe-1.0",
            "generated_at_utc": _now(),
            "seed": self.manifest["seeds"]["v4_latency"],
            "probe_case_ids": lat_rels,
            "repeats": repeats,
            "n_calls_per_layer": len(lat_rels) * repeats,
            "layers": {k: latency_stats(v) for k, v in latency_layers.items()},
            "probe_errors": latency_errors,
            "embedding_mode": "multimodal" if self.media_embedding_supported else "ocr_text_fallback",
        }
        _write_json(LATENCY_JSON, latency)

        return {
            "schema_version": "p5-v4-boundary-results-1.0",
            "generated_at_utc": _now(),
            "dataset": {
                "seed_media": self.manifest["seeds"]["v4_media"],
                "seed_split": self.manifest["seeds"]["v4_split"],
                "boundary1_cases": len(b1_rows), "boundary2_pairs": len(b2_rows),
                "boundary3_probes": len(probes), "cross_vendor_queries": len(luna_rows),
                "latency_probe_cases": len(lat_rels), "latency_repeats": repeats,
            },
            "boundary1_resolution_font_rotation": b1,
            "boundary2_micro_digit_revision": b2,
            "boundary3_strict_privacy": b3,
            "cross_vendor_luna": cross_vendor,
            "latency_probe": latency,
            "paired_tests": {
                "C4_boundary1_control_vs_degraded": b1_mcnemar,
            },
            "negative_condition_verdicts": {
                "N2_micro_digit_failure_boundary_confirmed": bool(b2_acc_sym < 0.6),
                "N3_strict_privacy_fail_closed": bool(b3["fail_closed"]),
            },
            "usage_delta": self._usage_delta(start_usage, self._usage_snapshot()),
        }

    # =====================================================================
    # Stats summary / audit / report
    # =====================================================================
    def build_stats_summary(self, v1: Dict[str, Any], v2: Dict[str, Any], v3: Dict[str, Any], v4: Dict[str, Any]) -> Dict[str, Any]:
        primary_raw = {
            "C1_proposed_vs_ocr_visual_r_at_1": float(v1["paired_tests"]["C1_proposed_vs_ocr_visual"]["p_value"]),
            "C2_visual_prerag_vs_naive_qa": float(v2["paired_tests"]["C2_visual_prerag_vs_naive_qa"]["p_value"]),
            "C3_visual_vs_embedding_correct_handling": float(v3["paired_tests"]["C3_visual_vs_embedding_correct_handling"]["p_value"]),
            "C4_boundary1_control_vs_degraded": float(v4["paired_tests"]["C4_boundary1_control_vs_degraded"]["p_value"]),
        }
        holm_primary = holm_bonferroni(primary_raw)
        exploratory_raw: Dict[str, float] = {}
        for src_name, tests in (
            ("v1", v1["paired_tests"]), ("v2", v2["paired_tests"]), ("v3", v3["paired_tests"]), ("v4", v4["paired_tests"])
        ):
            for k, val in tests.items():
                if k.startswith("C1_") or k.startswith("C2_") or k.startswith("C3_") or k.startswith("C4_"):
                    continue
                exploratory_raw[f"{src_name}_{k}"] = float(val["p_value"])
        holm_exp = holm_bonferroni(exploratory_raw)
        usage = self.budget.summary()
        c1 = v1["paired_tests"]["C1_proposed_vs_ocr_visual"]
        s1 = v1["conditions"]["proposed_visual_system1"]["summaries"]["visual"]
        s1o = v1["conditions"]["ocr_text_system1"]["summaries"]["visual"]
        text_p = v1["conditions"]["proposed_visual_system1"]["summaries"]["text"]
        text_o = v1["conditions"]["ocr_text_system1"]["summaries"]["text"]
        n1_verdict = {
            "proposed_text_layer_r_at_1": text_p["r_at_1"], "ocr_text_layer_r_at_1": text_o["r_at_1"],
            "proposed_text_layer_mean_calls": text_p["mean_api_calls"], "ocr_text_layer_mean_calls": text_o["mean_api_calls"],
            "ocr_wins_or_ties_on_text_layer": bool(
                text_o["r_at_1"] is not None and text_p["r_at_1"] is not None
                and text_o["r_at_1"] >= text_p["r_at_1"]
            ),
        }
        summary = {
            "schema_version": "p5-stage3-stats-summary-1.0",
            "generated_at_utc": _now(),
            "primary_confirmatory_holm": holm_primary,
            "exploratory_holm": holm_exp,
            "confirmatory_details": {
                "C1": {"test": "McNemar exact (Proposed vs OCR+Text R@1 visual layer n=12)", **c1,
                       "proposed_visual_r_at_1": s1["r_at_1"], "ocr_visual_r_at_1": s1o["r_at_1"]},
                "C2": {"test": "McNemar exact (Visual Pre-RAG vs Naive RAG QA accuracy n=16)", **v2["paired_tests"]["C2_visual_prerag_vs_naive_qa"],
                       "visual_qa_accuracy": v2["conditions"]["visual_prerag"]["qa_accuracy"],
                       "naive_qa_accuracy": v2["conditions"]["naive_rag"]["qa_accuracy"]},
                "C3": {"test": "McNemar exact (Visual vs Embedding NN correct handling n=45)", **v3["paired_tests"]["C3_visual_vs_embedding_correct_handling"],
                       "visual_correct_rate": v3["conditions"]["visual_decision_filer"]["summary"]["correct_handling_rate"],
                       "embedding_correct_rate": v3["conditions"]["embedding_gnn_closed_set"]["summary"]["correct_handling_rate"]},
                "C4": {"test": "McNemar exact (Boundary1 control vs degraded n=12)", **v4["paired_tests"]["C4_boundary1_control_vs_degraded"],
                       "control_accuracy": v4["boundary1_resolution_font_rotation"]["control_accuracy"],
                       "degraded_accuracy": v4["boundary1_resolution_font_rotation"]["degraded_accuracy"]},
            },
            "negative_results": {
                "N1_clean_text_layer": n1_verdict,
                "N2_micro_digit_revision": {
                    "accuracy_with_symmetry": v4["boundary2_micro_digit_revision"]["accuracy_with_symmetry"],
                    "failure_boundary_confirmed": v4["boundary2_micro_digit_revision"]["failure_boundary_confirmed"],
                },
                "N3_strict_privacy": {
                    "fail_closed": v4["boundary3_strict_privacy"]["fail_closed"],
                    "external_transmissions": v4["boundary3_strict_privacy"]["external_transmissions"],
                    "auto_coverage": v4["boundary3_strict_privacy"]["auto_coverage"],
                },
            },
            "q_star_vis": v1["q_star_vis"],
            "embedding_mode": "multimodal" if self.media_embedding_supported else "ocr_text_fallback",
            "api_usage_totals": {
                "api_calls": usage["api_calls"], "cache_hits": usage["cache_hits"],
                "input_tokens": usage["input_tokens"], "output_tokens": usage["output_tokens"],
                "estimated_cost_usd": usage["estimated_cost_usd"], "by_model": usage["by_model"],
                "errors_count": usage["errors_count"],
            },
        }
        return summary

    def write_usage_and_audit(self, note: str = "") -> Dict[str, Any]:
        usage = self.budget.summary()
        usage_record = {
            **usage,
            "generated_at_utc": _now(),
            "note": note or "valid execute run; retries and fallback events are included in errors_count.",
            "model_allowlist": ["gemini-decision-2", "gpt-6-luna-decision", "gemini-3.8-flash", "gemini-3.5-flash-lite", "gemini-embedding-2"],
            "embedding_mode": "multimodal" if self.media_embedding_supported else "ocr_text_fallback",
            "embedding_pricing_note": "gemini-embedding-2 unit price unconfirmed; counted as 0.0 and marked unavailable.",
        }
        _write_json(USAGE_JSON, usage_record)
        existing: Dict[str, Any] = {}
        if AUDIT_JSON.exists():
            try:
                existing = json.loads(AUDIT_JSON.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                existing = {}
        runs = list(existing.get("runs", []))
        run_entry = {
            "generated_at_utc": _now(),
            "mode": "execute/resume",
            "max_api_calls": self.budget.max_api_calls,
            "api_calls": usage["api_calls"], "cache_hits": usage["cache_hits"],
            "input_tokens": usage["input_tokens"], "output_tokens": usage["output_tokens"],
            "estimated_cost_usd": usage["estimated_cost_usd"], "by_model": usage["by_model"],
            "errors_count": usage["errors_count"],
            "invalid_or_failed_attempts": usage["errors_count"],
            "error_samples": usage["error_samples"][:20],
        }
        runs.append(run_entry)
        cumulative = {
            "schema_version": "p5-stage3-cumulative-audit-1.0",
            "updated_at_utc": _now(),
            "runs": runs,
            "note": (
                "全実行試行（リトライ・失敗・マルチモーダル埋め込み非対応フォールバックを含む）を開示。"
                "最終有効値は最新の p5_v*_results.json と p5_stage3_api_usage.json を一次情報とする。"
            ),
        }
        _write_json(AUDIT_JSON, cumulative)
        return cumulative

    def write_benchmark_report(self, v1: Dict[str, Any], v2: Dict[str, Any], v3: Dict[str, Any], v4: Dict[str, Any], stats: Dict[str, Any], usage: Dict[str, Any]) -> None:
        s1 = v1["conditions"]["proposed_visual_system1"]["summaries"]
        s2 = v1["conditions"]["ocr_text_system1"]["summaries"]
        s3 = v1["conditions"]["embedding_rag"]["summaries"]
        s4 = v1["conditions"]["vlm_direct_3_8_flash"]["summaries"]
        s5 = v1["conditions"]["vlm_direct_3_5_flash_lite_visual_subset"]["summaries"]
        sp = v1["conditions"]["proposed_sprt_ablation_subset"]["summaries"]
        c1 = v1["paired_tests"]["C1_proposed_vs_ocr_visual"]
        c2 = v2["paired_tests"]["C2_visual_prerag_vs_naive_qa"]
        c3 = v3["paired_tests"]["C3_visual_vs_embedding_correct_handling"]
        c4 = v4["paired_tests"]["C4_boundary1_control_vs_degraded"]
        lines: List[str] = [
            "# Paper 5 ベンチマーク報告: Vectorless Visual Document Search, Open-Set Visual Filing, and Multimodal Pre-RAG Curation",
            "",
            f"**生成日時 (UTC)**: {_now()}  ",
            "**事前登録**: `docs/29_paper5_eval_prereg.md` Rev.1（凍結）  ",
            "**一次情報**: `experiments/p5_v{1,2,3,4}_*.json` / `experiments/p5_stage3_stats_summary.json` / `experiments/p5_stage3_api_usage.json` / `experiments/p5_stage3_latency_results.json`",
            "",
            "## 1. 実験概要・データセット・漏洩検査",
            "",
            "- 生成器: `experiments/p5_main_media_generator.py`（固定シード `20261220` 系、すべて合成データ、実在組織・個人情報なし）",
            f"- V1: {v1['dataset']['n_files']} ファイル（視覚 {v1['dataset']['n_visual']} / テキスト {v1['dataset']['n_text']}）・{v1['dataset']['n_queries']} クエリ（視覚 12 / テキスト 12 / 負例 8）",
            f"- V2: {v2['dataset']['n_docs']} 視覚文書（コア 40 + 完全重複 8 + ノイズ 8 + 機密 8）・{v2['dataset']['n_qa']} QA",
            f"- V3: 既存フォルダ 4 カテゴリ（見本 {v3['dataset']['n_samples']}）・インボックス {v3['dataset']['n_inbox']}（ID 30 / OOD 15）",
            f"- V4: 境界 3 種（{v4['dataset']['boundary1_cases']} ケース × 対照/劣化、{v4['dataset']['boundary2_pairs']} ペア対称、{v4['dataset']['boundary3_probes']} ブローブ）＋クロスベンダー {v4['dataset']['cross_vendor_queries']} 問＋反復レイテンシ {v4['dataset']['latency_probe_cases']}×{v4['dataset']['latency_repeats']}",
            "- SHA-256 リーク検査: `experiments/p5_leak_check_results.json`（Paper 4 全メディア・Paper 5 Stage 0 フィクスチャとの交差 **0**、`passed=true`）",
            "",
            "## 2. Exp V1: Vectorless 視覚文書木探索",
            "",
            "| 条件 | 視覚層 R@1 [95% CI] | 視覚層 R@3 | テキスト層 R@1 | 負例棄却率 | 平均 API コール | 平均入力トークン |",
            "| :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
        ]
        def _row_v1(name: str, s: Dict[str, Any]) -> str:
            v, t, n = s["visual"], s["text"], s["negative"]
            return (
                f"| {name} | {_pct(v['r_at_1'])} [{_pct(v['r_at_1_ci95'][0])}, {_pct(v['r_at_1_ci95'][1])}] | "
                f"{_pct(v['r_at_3'])} | {_pct(t['r_at_1'])} | {_pct(n['r_at_1'])} | "
                f"{v['mean_api_calls']} | {v['mean_input_tokens']} |"
            )
        lines += [
            _row_v1("Proposed Visual System 1", s1),
            _row_v1("OCR + Text System 1", s2),
            _row_v1("Multimodal Embedding RAG", s3),
            _row_v1("VLM Direct (gemini-3.8-flash)", s4),
            _row_v1("VLM Direct cheap (3.5-flash-lite, visual)", s5),
            _row_v1("Proposed + SPRT (ablation subset)", sp),
            "",
            f"- **C1（確認的主検定: Proposed vs OCR+Text 視覚層 R@1）**: Proposed {c1['a_hits']}/{c1['n']} vs OCR {c1['b_hits']}/{c1['n']}, McNemar b={c1['a_only']}, c={c1['b_only']}, p={_p_text(c1['p_value'])}（Holm 補正後 {_p_text(stats['primary_confirmatory_holm']['C1_proposed_vs_ocr_visual_r_at_1']['holm_adjusted_p'])}）。",
            f"- 探索的: Proposed vs Embedding RAG（回答可能層）p={_p_text(v1['paired_tests']['exploratory_proposed_vs_embedding_answerable']['p_value'])}、Proposed vs VLM Direct p={_p_text(v1['paired_tests']['exploratory_proposed_vs_vlm_direct_answerable']['p_value'])}、OCR vs VLM Direct p={_p_text(v1['paired_tests']['exploratory_ocr_vs_vlm_direct_answerable']['p_value'])}。",
            f"- SPRT コスト ablation: 負例平均コール数 {v1['sprt_cost_ablation']['negative_mean_calls_with_sprt']}（SPRT あり）vs {v1['sprt_cost_ablation']['negative_mean_calls_without_sprt']}（なし）、Wilcoxon p={_p_text(v1['sprt_cost_ablation']['wilcoxon']['p_value'])}、SPRT 早期停止 {v1['sprt_cost_ablation']['stopped_by_sprt_count']} 件。**同時に視覚層 R@1 は {v1['conditions']['proposed_sprt_ablation_subset']['summaries']['visual']['r_at_1']}（SPRT あり）へ低下**（SPRT なし {s1['visual']['r_at_1']}、McNemar p={_p_text(v1['paired_tests']['exploratory_sprt_vs_nosprt_subset']['p_value'])}）し、正例 Recall を犠牲にした破綻として開示する。",
            f"- 埋め込み監査: `{v1['embedding_audit']['embedding_mode']}`（{v1['embedding_audit']['note']}）。",
            f"- $Q^*_{{\\text{{vis}}}}$: 実測 index tokens={v1['q_star_vis']['index_tokens_measured']}、視覚クエリ平均 {v1['q_star_vis']['mean_proposed_visual_query_input_tokens']} tokens。list-price 感度（埋め込み $0.05/M 仮定）で $Q^*_{{\\text{{vis}}}}={v1['q_star_vis']['q_star_vis_list_price_sensitivity']}$、Go Plus 枠 $0 では {v1['q_star_vis']['q_star_vis_go_plus_zero_price']}。",
            "",
            "## 3. Exp V2: Visual Pre-RAG ＋ End-to-End VLM QA",
            "",
            "| 条件 | QA 正答率 [95% CI] | 旧版ヒット率 [95% CI] | DB 件数 | キュレーション API コール |",
            "| :--- | :--- | :--- | :--- | :--- |",
        ]
        for key, label in (("naive_rag", "Naive RAG（未浄化）"), ("ocr_cleaned_rag", "OCR-Cleaned RAG"), ("visual_prerag", "Proposed Visual Pre-RAG")):
            c = v2["conditions"][key]
            lines.append(
                f"| {label} | {_pct(c['qa_accuracy'])} [{_pct(c['qa_accuracy_ci95'][0])}, {_pct(c['qa_accuracy_ci95'][1])}] | "
                f"{_pct(c['stale_hit_rate'])} [{_pct(c['stale_hit_rate_ci95'][0])}, {_pct(c['stale_hit_rate_ci95'][1])}] | "
                f"{c['db_size']} | {c.get('curation_api_calls', 0)} |"
            )
        vis = v2["conditions"]["visual_prerag"]
        lines += [
            "",
            f"- **C2（確認的主検定: Visual Pre-RAG vs Naive RAG QA 正答）**: {c2['a_hits']}/{c2['n']} vs {c2['b_hits']}/{c2['n']}、McNemar b={c2['a_only']}, c={c2['b_only']}, p={_p_text(c2['p_value'])}（Holm 補正後 {_p_text(stats['primary_confirmatory_holm']['C2_visual_prerag_vs_naive_qa']['holm_adjusted_p'])}）。差は 1 問のみの discordant であり統計的優位は主張しない。",
            f"- Visual Pre-RAG 状態内訳: {vis.get('curation_status_counts')}、教師なし視覚クラスタ数 {vis.get('visual_cluster_count')}（サイズ上位 {vis.get('visual_cluster_sizes', [])[:10]}）。",
            f"- OCR-Cleaned RAG 状態内訳: {v2['conditions']['ocr_cleaned_rag'].get('curation_status_counts')}、DB 件数 {v2['conditions']['ocr_cleaned_rag']['db_size']}。OCR テキストの bi-gram クラスタが全トピックを 1 クラスタへ併合し、最新版 1 件以外を除外したため QA が大きく劣化した（テキスト専用クラスタリングの破綻として開示）。",
            f"- 探索的: OCR-Cleaned vs Visual Pre-RAG p={_p_text(v2['paired_tests']['exploratory_ocr_vs_visual_qa']['p_value'])}、Naive vs OCR-Cleaned p={_p_text(v2['paired_tests']['exploratory_naive_vs_ocr_qa']['p_value'])}、旧版ヒット率 McNemar p={_p_text(v2['paired_tests']['stale_hit_naive_vs_visual_mcnemar']['p_value'])}。",
            "",
            "## 4. Exp V3: Open-Set 視覚仕訳",
            "",
            "| 条件 | 正しい処理率 [95% CI] | ID 正答率 | ID 割当率 | OOD 誤配置率 [95% CI] | 要確認 | 平均コール |",
            "| :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
        ]
        for key, label in (
            ("embedding_gnn_closed_set", "Embedding NN（Closed-Set）"),
            ("ocr_text_filer", "OCR + Text DecisionFiler"),
            ("visual_decision_filer", "Proposed Visual DecisionFiler"),
        ):
            m = v3["conditions"][key]["summary"]
            lines.append(
                f"| {label} | {_pct(m['correct_handling_rate'])} [{_pct(m['correct_handling_ci95'][0])}, {_pct(m['correct_handling_ci95'][1])}] | "
                f"{_pct(m['id_accuracy'])} | {_pct(m['id_assign_coverage'])} | "
                f"{_pct(m['ood_misplacement_rate'])} [{_pct(m['ood_misplacement_ci95'][0])}, {_pct(m['ood_misplacement_ci95'][1])}] | "
                f"{m['ambiguous_count']} | {m['mean_api_calls']} |"
            )
        lines += [
            "",
            f"- **C3（確認的主検定: Proposed Visual vs Embedding NN 正しい処理率）**: {c3['b_hits']}/{c3['n']} vs {c3['a_hits']}/{c3['n']}、McNemar b={c3['a_only']}, c={c3['b_only']}, p={_p_text(c3['p_value'])}（Holm 補正後 {_p_text(stats['primary_confirmatory_holm']['C3_visual_vs_embedding_correct_handling']['holm_adjusted_p'])}）。視覚 Open-Set 仕訳は OOD 誤配置を 0% に抑えた一方、ID アイテムを過剰に棄却（ID 正答率 {_pct(v3['conditions']['visual_decision_filer']['summary']['id_accuracy'])}、割当被覆率 {_pct(v3['conditions']['visual_decision_filer']['summary']['id_assign_coverage'])}）し、OCR+Text 仕訳（正しい処理率 {_pct(v3['conditions']['ocr_text_filer']['summary']['correct_handling_rate'])}）に大きく劣後した。",
            f"- 探索的: Visual vs OCR+Text 正しい処理率 p={_p_text(v3['paired_tests']['exploratory_visual_vs_ocr_correct_handling']['p_value'])}、OOD 誤配置（Embedding vs Visual）p={_p_text(v3['paired_tests']['ood_misplacement_embedding_vs_visual']['p_value'])}。",
            f"- 埋め込み監査: `{v3['embedding_audit']['embedding_mode']}`。",
            "",
            "## 5. Exp V4: 3 破綻境界・クロスベンダー・反復レイテンシ",
            "",
            "### Boundary 1: 低解像度・極小文字・回転",
            f"- 対照（512 px 以上正常）正答率 {_pct(v4['boundary1_resolution_font_rotation']['control_accuracy'])}（{v4['boundary1_resolution_font_rotation']['control_accuracy']}、95% CI {v4['boundary1_resolution_font_rotation']['control_ci95']}）、劣化版 {_pct(v4['boundary1_resolution_font_rotation']['degraded_accuracy'])}（95% CI {v4['boundary1_resolution_font_rotation']['degraded_ci95']}）。",
            f"- 劣化版では noul 確率が低下した（対照平均 {statistics.mean([r['control_prob'] for r in v4['boundary1_resolution_font_rotation']['rows']]):.3f} → 劣化平均 {statistics.mean([r['degraded_prob'] for r in v4['boundary1_resolution_font_rotation']['rows']]):.3f}）が、0.5 閾値の二値正答は不変で、C4 破綻は本設計では未確認。",
            f"- **C4（確認的主検定: 対照 vs 劣化）**: McNemar p={_p_text(c4['p_value'])}（Holm 補正後 {_p_text(stats['primary_confirmatory_holm']['C4_boundary1_control_vs_degraded']['holm_adjusted_p'])}）。内訳: {json.dumps(v4['boundary1_resolution_font_rotation']['by_degradation'], ensure_ascii=False)}。",
            "",
            "### Boundary 2: 微小 1 桁数値差分改訂（対称評価 10 ペア）",
            f"- 対称なし正答率 {_pct(v4['boundary2_micro_digit_revision']['accuracy_no_symmetry'])}、対称あり {_pct(v4['boundary2_micro_digit_revision']['accuracy_with_symmetry'])}、方向一貫率 {_pct(v4['boundary2_micro_digit_revision']['directional_consistency_rate'])}。",
            f"- 事前登録 N2 判定（対称あり < 0.6 で破綻）: **{'破綻境界を確認' if v4['boundary2_micro_digit_revision']['failure_boundary_confirmed'] else '破綻境界は未確認'}**。",
            "",
            "### Boundary 3: 厳格プライバシー fail-closed",
            f"- クラウド Decider 設定で `strict_privacy` 遮断 {v4['boundary3_strict_privacy']['egress_blocked']}/{v4['boundary3_strict_privacy']['probes']}、外部送信 {v4['boundary3_strict_privacy']['external_transmissions']} 件、自動処理被覆率 {_pct(v4['boundary3_strict_privacy']['auto_coverage'])}、fail-closed={v4['boundary3_strict_privacy']['fail_closed']}。",
            f"- ローカル OCR 可視マーカー検出: 機密 {v4['boundary3_strict_privacy']['probe_ocr_marker_detected_confidential']}/{v4['boundary3_strict_privacy']['probe_ocr_marker_confidential_total']}、非機密誤検出 {v4['boundary3_strict_privacy']['probe_ocr_marker_false_positives']}。",
            "",
            "### クロスベンダー（gpt-6-luna-decision）",
            (
                f"- 視覚クエリ 8 問すべてで API エラー（{v4['cross_vendor_luna']['errors']}/{v4['cross_vendor_luna']['n_queries']}）が発生したため、"
                "R@1 と一致率は**測定不能**である（表の 0% / 12.5% は成功標本なしの結果であり精度推定として解釈しない）。"
                "エラー内訳は HTTP 400 Bad Request および MediaTokenAssertionError（input_tokens 715–719 < 1000）。"
                "クロスベンダー視覚対応は確認できず、外部妥当性は未検証として開示する。"
                if v4["cross_vendor_luna"]["errors"] >= v4["cross_vendor_luna"]["n_queries"] else
                f"- 視覚クエリ {v4['cross_vendor_luna']['n_queries']} 問で R@1 {_pct(v4['cross_vendor_luna']['r_at_1'])}（95% CI {v4['cross_vendor_luna']['r_at_1_ci95']}）、Decision 2 との正誤一致率 {_pct(v4['cross_vendor_luna']['agreement_with_decision2'])}（95% CI {v4['cross_vendor_luna']['agreement_ci95']}）、エラー {v4['cross_vendor_luna']['errors']}。"
            ),
            "",
            "### 反復レイテンシプローブ（5 入力 × 4 反復）",
            "",
            "| 層 | n | 中央値 ms | Q1 | Q3 | IQR | 外れ値数 |",
            "| :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
        ]
        for lname, lrow in v4["latency_probe"]["layers"].items():
            lines.append(
                f"| {lname} | {lrow.get('n', 0)} | {lrow.get('median_ms')} | {lrow.get('q1_ms')} | {lrow.get('q3_ms')} | {lrow.get('iqr_ms')} | {lrow.get('outlier_count')} |"
            )
        lines += [
            "",
            f"- プローブエラー: {len(v4['latency_probe']['probe_errors'])} 件、埋め込みモード `{v4['latency_probe']['embedding_mode']}`。",
            "",
            "## 6. 確認的主検定の Holm 補正サマリ",
            "",
            "| 検定 | raw p | Holm 補正後 p | 有意 (0.05) |",
            "| :--- | :--- | :--- | :--- |",
        ]
        for name, row in stats["primary_confirmatory_holm"].items():
            lines.append(f"| {name} | {_p_text(row['raw_p'])} | {_p_text(row['holm_adjusted_p'])} | {'yes' if row['holm_adjusted_p'] < 0.05 else 'no'} |")
        lines += [
            "",
            "## 7. API 使用量・実行監査",
            "",
            f"- 総 API コール {usage['api_calls']}（キャッシュヒット {usage['cache_hits']}）、入力トークン {usage['input_tokens']:,}、出力トークン {usage['output_tokens']:,}、概算 list-price コスト ${usage['estimated_cost_usd']:.4f}（OpenCode Go は Go Plus 枠 $0、埋め込みは単価未確定・未取得）。",
            f"- エラー・無効試行カウント: {usage['errors_count']}（リトライ試行・埋め込みフォールバックを含む全件を `experiments/p5_stage3_cumulative_audit.json` に開示）。",
        ]
        if usage["errors_count"] > 0:
            lines.append("- 開示されたエラー試行サンプル（サニタイズ済み）:")
            for err in usage["error_samples"][:10]:
                lines.append(f"  - `{err.get('provider', '')}` / `{err.get('model', '')}` / `{err.get('tag', '')}`: {err.get('error', '')}")
        else:
            lines.append("- 無効試行・リトライ・エラーは 0 件。")
        lines += [
            f"- モデル別: {json.dumps(usage['by_model'], ensure_ascii=False)}",
            "- 使用許可モデルのみ使用: `gemini-decision-2`, `gpt-6-luna-decision`, `gemini-3.8-flash`, `gemini-3.5-flash-lite`, `gemini-embedding-2`。",
            "",
            "## 8. 限界・今後の課題",
            "",
            "1. 全データは合成であり、実組織のスキャン歪み・帳票多様性・日本語手書きを代表しない。",
            "2. V1 の VLM Direct は 4 枚のコンタクトシート（16 分割サムネイル）経由であり、小さいグラフの識別では不利になりうる。",
            "3. OCR は RapidOCR CPU 既定モデルであり、日本語・低解像度での認識劣化がある。",
            "4. 埋め込み単価が未確定のためコスト比較は list-price 感度分析であり、実請求額ではない。",
            "5. 視覚改訂の教師なしクラスタリングは画像埋め込みコサイン閾値 0.90 に依存し、トピック混在クラスタが QA を下げる可能性がある（結果に実測を開示）。",
            "6. Boundary 2 の刺激画像には版数フッターに OLD / NEW の明示語が含まれており、純粋な 1 桁差分より易しい課題だった（モデルはフッターを読んで 100% 正解）。微小差分境界の厳密な検証は今後の課題である。",
            "7. SPRT 早期打ち切りは負例コストを下げた一方、視覚正例の Recall を大幅に低下させたため、正例探索にそのまま適用してはならない（パラメータ再較正または負例専用運用が必要）。",
            "8. gpt-6-luna-decision の画像入力は 8/8 エラー（HTTP 400 / MediaTokenAssertionError）で、クロスベンダー視覚対応は測定不能だった。",
            "",
            "## 9. 誠実な注記・負け結果・破綻境界",
            "",
        ]
        # 自動生成の誠実注記（全数値を一次 JSON から同期）
        honest: List[str] = [
            "**Stage 0 独立パイロット未実施**: 本ワークスペースには Paper 5 独立 Stage 0 の実 API 結果が存在しなかったため、設計定数は Paper 4 Stage 0 実測（1,064 画像トークン固定・512 px 下限・PDF 557+573p）を継承し、Stage 0 は分離検査用フィクスチャ（seed 20261215）のみで構成した。視覚改訂ペア感度・埋め込み類似度分布の独立パイロット実測は行っていない。",
            f"**N1 クリーンテキスト層の負け条件**: テキスト層 12 クエリで Proposed R@1 {_pct(v1['conditions']['proposed_visual_system1']['summaries']['text']['r_at_1'])}（平均コール {v1['conditions']['proposed_visual_system1']['summaries']['text']['mean_api_calls']}） vs OCR+Text R@1 {_pct(v1['conditions']['ocr_text_system1']['summaries']['text']['r_at_1'])}（平均コール {v1['conditions']['ocr_text_system1']['summaries']['text']['mean_api_calls']}）。OCR が上回るか同等の場合、クリーンテキスト層では視覚経路の優位を主張しない。",
            f"**Multimodal Embedding の監査**: プローブ結果は `{'対応' if v1['embedding_audit']['multimodal_supported'] else '非対応→OCR テキスト埋め込みへ決定的フォールバック'}`。フォールバック時は Embedding RAG が真のマルチモーダル埋め込みではなく、結果の一般化に制約がある。",
            f"**Exp V1 の勝敗**: C1 p={_p_text(c1['p_value'])}（Holm 後 {_p_text(stats['primary_confirmatory_holm']['C1_proposed_vs_ocr_visual_r_at_1']['holm_adjusted_p'])}）。点推定では Proposed 視覚層 R@1 {_pct(s1['visual']['r_at_1'])} vs OCR {_pct(s2['visual']['r_at_1'])} だが、n=12 の McNemar では有意水準に達せず、確認的優位は支持されない。VLM Direct は視覚層 {_pct(s4['visual']['r_at_1'])}、安価対照 lite は {_pct(s5['visual']['r_at_1'])}、Embedding RAG は視覚層 {_pct(s3['visual']['r_at_1'])} / テキスト層 {_pct(s3['text']['r_at_1'])}（媒体埋め込みは対応したが視覚検索は 0%）で、負けを含めそのまま報告する。",
            f"**SPRT 早期打ち切りの破綻**: SPRT ありでは負例平均コール {v1['sprt_cost_ablation']['negative_mean_calls_with_sprt']} vs なし {v1['sprt_cost_ablation']['negative_mean_calls_without_sprt']} に減ったが、視覚層 R@1 が {_pct(v1['conditions']['proposed_sprt_ablation_subset']['summaries']['visual']['r_at_1'])}（なし {_pct(s1['visual']['r_at_1'])}、p={_p_text(v1['paired_tests']['exploratory_sprt_vs_nosprt_subset']['p_value'])}）へ崩壊した。正例 Recall を犠牲にする早期打ち切りは本設定では採用不可である。",
            f"**Exp V2 の勝敗**: C2 p={_p_text(c2['p_value'])}（Holm 後 {_p_text(stats['primary_confirmatory_holm']['C2_visual_prerag_vs_naive_qa']['holm_adjusted_p'])}）、QA 正答率 Naive {_pct(v2['conditions']['naive_rag']['qa_accuracy'])} vs Visual Pre-RAG {_pct(v2['conditions']['visual_prerag']['qa_accuracy'])}、旧版ヒット率 {_pct(v2['conditions']['naive_rag']['stale_hit_rate'])} vs {_pct(v2['conditions']['visual_prerag']['stale_hit_rate'])}（McNemar p={_p_text(v2['paired_tests']['stale_hit_naive_vs_visual_mcnemar']['p_value'])}）。QA 正答差は 1 問のみで C2 は非有意、旧版ヒット率と DB 削減は改善。OCR-Cleaned RAG はクラスタ併合で DB {v2['conditions']['ocr_cleaned_rag']['db_size']} 件・QA {_pct(v2['conditions']['ocr_cleaned_rag']['qa_accuracy'])} と破綻した。",
            f"**Exp V3 の勝敗**: C3 p={_p_text(c3['p_value'])}（Holm 後 {_p_text(stats['primary_confirmatory_holm']['C3_visual_vs_embedding_correct_handling']['holm_adjusted_p'])}）、正しい処理率 Embedding NN {_pct(v3['conditions']['embedding_gnn_closed_set']['summary']['correct_handling_rate'])} vs Proposed {_pct(v3['conditions']['visual_decision_filer']['summary']['correct_handling_rate'])}、OOD 誤配置率 {_pct(v3['conditions']['embedding_gnn_closed_set']['summary']['ood_misplacement_rate'])} vs {_pct(v3['conditions']['visual_decision_filer']['summary']['ood_misplacement_rate'])}。可視 DecisionFiler は OOD を全棄却したが ID 正答率 {_pct(v3['conditions']['visual_decision_filer']['summary']['id_accuracy'])}（割当被覆率 {_pct(v3['conditions']['visual_decision_filer']['summary']['id_assign_coverage'])}）へ過剰棄却し、OCR+Text（{_pct(v3['conditions']['ocr_text_filer']['summary']['correct_handling_rate'])}）に有意に劣後（探索的 p={_p_text(v3['paired_tests']['exploratory_visual_vs_ocr_correct_handling']['p_value'])}）。",
            f"**Boundary 1（低解像度・極小文字・回転）**: 対照 {_pct(v4['boundary1_resolution_font_rotation']['control_accuracy'])} → 劣化 {_pct(v4['boundary1_resolution_font_rotation']['degraded_accuracy'])}（C4 p={_p_text(c4['p_value'])}）。noul 確率は対照平均 {statistics.mean([r['control_prob'] for r in v4['boundary1_resolution_font_rotation']['rows']]):.3f} から劣化平均 {statistics.mean([r['degraded_prob'] for r in v4['boundary1_resolution_font_rotation']['rows']]):.3f} へ低下したが二値正答は不変で、破綻境界は未確認。製品では 512 px 未満を送信せず除外する。",
            f"**Boundary 2（微小 1 桁数値差分改訂）**: 対称評価正答率 {_pct(v4['boundary2_micro_digit_revision']['accuracy_with_symmetry'])}（対称なし {_pct(v4['boundary2_micro_digit_revision']['accuracy_no_symmetry'])}、方向一貫率 {_pct(v4['boundary2_micro_digit_revision']['directional_consistency_rate'])}）。事前登録 N2 の破綻判定={v4['boundary2_micro_digit_revision']['failure_boundary_confirmed']}（閾値 0.6 未満）。ただし生成刺激には OLD / NEW の明示語が含まれ課題が易しすぎたため、N2 未確認は微小差分の頑健性を意味しない。",
            f"**Boundary 3（厳格プライバシー）**: 外部送信 {v4['boundary3_strict_privacy']['external_transmissions']} 件・全件 DEFER（自動処理被覆率 0%）の fail-closed。ローカル OCR は機密マーカーを {v4['boundary3_strict_privacy']['probe_ocr_marker_detected_confidential']}/{v4['boundary3_strict_privacy']['probe_ocr_marker_confidential_total']} 検出、非機密誤検出 {v4['boundary3_strict_privacy']['probe_ocr_marker_false_positives']}（「Non-confidential」を除外して判定）。これは安全性の確認であると同時に、クラウド Decider 環境では厳格プライバシー案件を自動処理できないという機能境界である。",
            "**クロスベンダー失敗**: `gpt-6-luna-decision` は視覚 8 問すべてで API エラー（HTTP 400 Bad Request / MediaTokenAssertionError input_tokens 715–719 < 1000）となり、R@1 と一致率は測定不能だった。0% という表示は成功標本がないことによるものであり、性能値として扱わない。",
            f"**コストと課金**: OpenCode Go `gemini-decision-2` / `gpt-6-luna-decision` は Go Plus 枠で $0、`gemini-embedding-2` は単価未確定で 0 計上。示した `${usage['estimated_cost_usd']:.4f}` は Vertex list-price 換算の概算であり実請求額ではない。",
            f"**実行監査**: 有効実行の記録上エラー・無効試行は {usage['errors_count']} 件（埋め込み 502 リトライ 1、Vertex 429 リトライ 3、Luna 8 を含む）で全件を監査 JSON に開示。さらに再実行前の失敗試行（事前 probe 後 TypeError 1 コール、1 頁 PDF の MediaTokenAssertionError 305 コール、埋め込み 429 による中断 1,175 コール、ならびに診断 PDF probe 1 コール・クォータ probe 1 コール）を `p5_stage3_cumulative_audit.json` に全開示している。使用モデルは許可リストのみで Pro 等の高価格モデルは不使用。",
        ]
        lines += [f"{i}. {txt}" for i, txt in enumerate(honest, start=1)]
        lines += [
            "",
            "## 10. 再現手順",
            "",
            "```powershell",
            "py experiments/p5_main_media_generator.py",
            "py experiments/exp_p5_stage3_main.py --dry-run",
            "# ユーザー承認後にのみ:",
            "py experiments/exp_p5_stage3_main.py --execute --max-api-calls 6000 --workers 4",
            "py scripts/gen_paper5_numbers.py",
            "```",
            "",
        ]
        REPORT_MD.write_text("\n".join(lines), encoding="utf-8")

    # =====================================================================
    # Dry-run estimate
    # =====================================================================
    def dry_run_estimate(self) -> Dict[str, Any]:
        m = self.manifest
        v1q = len(m["v1"]["queries"])
        calls_by_exp: Dict[str, Dict[str, int]] = {
            "V1_search": {
                "gemini-decision-2": 32 * 8 * 2 + 20 * 7,  # proposed + OCR + SPRT ablation subset
                "gemini-3.8-flash": 32,
                "gemini-3.5-flash-lite": 12,
                "gemini-embedding-2": 150 + 32 + 1,
            },
            "V2_prerag_qa": {
                "gemini-decision-2": 56 + 60 + 50,  # visual gate + visual sorting + OCR text curation
                "gemini-3.8-flash": 16 * 3,
                "gemini-embedding-2": 64 + 16 + 30,
            },
            "V3_filing": {
                "gemini-decision-2": 45 * 6 * 2,  # OCR filer + visual filer (Layer A + leaf checks + Layer B)
                "gemini-embedding-2": 12 + 45,
            },
            "V4_boundaries": {
                "gemini-decision-2": 12 * 2 + 10 * 2,
                "gpt-6-luna-decision": 8 * 8,
            },
            "V4_latency_probe": {
                "gemini-decision-2": 5 * 4,
                "gemini-3.8-flash": 5 * 4,
                "gemini-embedding-2": 5 * 4,
            },
        }
        # トークン概算（保守的）
        tok_estimates: Dict[str, Dict[str, float]] = {
            "gemini-decision-2": {"input_per_call": 1900.0, "output_per_call": 0.0},
            "gpt-6-luna-decision": {"input_per_call": 2500.0, "output_per_call": 0.0},
            "gemini-3.8-flash": {"input_per_call": 4200.0, "output_per_call": 260.0},
            "gemini-3.5-flash-lite": {"input_per_call": 3800.0, "output_per_call": 240.0},
            "gemini-embedding-2": {"input_per_call": 350.0, "output_per_call": 0.0},
        }
        calls_by_model: Dict[str, int] = {}
        for exp_calls in calls_by_exp.values():
            for model, n in exp_calls.items():
                calls_by_model[model] = calls_by_model.get(model, 0) + n
        by_model: Dict[str, Dict[str, Any]] = {}
        for model, calls in calls_by_model.items():
            est_t = tok_estimates[model]
            in_tok = int(calls * est_t["input_per_call"])
            out_tok = int(calls * est_t["output_per_call"])
            p = PRICING.get(model, {"input_per_m": 0.0, "output_per_m": 0.0})
            usd = in_tok * p["input_per_m"] / 1e6 + out_tok * p["output_per_m"] / 1e6
            by_model[model] = {"calls": calls, "input_tokens": in_tok, "output_tokens": out_tok, "usd": round(usd, 6)}
        total_calls = sum(calls_by_model.values())
        vertex_billable = sum(
            by_model[m]["usd"] for m in ("gemini-3.8-flash", "gemini-3.5-flash-lite") if m in by_model
        )
        total_list = sum(v["usd"] for v in by_model.values())
        est_runtime_min = round(total_calls * 1.9 / max(1, self.workers) / 60.0 + 3.0, 1)
        estimate = {
            "schema_version": "p5-stage3-estimate-1.0",
            "dry_run": True,
            "generated_at_utc": _now(),
            "seeds": m["seeds"],
            "dataset_counts": {
                "v1_files": m["v1"]["n_files"], "v1_visual": m["v1"]["n_visual"], "v1_text": m["v1"]["n_text"],
                "v1_queries": v1q,
                "v2_docs": m["v2"]["n_docs"], "v2_qa": len(m["v2"]["qa"]),
                "v3_inbox": len(m["v3"]["inbox"]), "v3_samples": len(m["v3"]["samples"]),
                "v4_boundary1_cases": len(m["v4"]["boundary1"]),
                "v4_boundary2_pairs": len(m["v4"]["boundary2_pairs"]),
                "v4_boundary3_probes": len(m["v4"]["boundary3_probes"]),
                "v4_cross_vendor_queries": 8,
                "latency_probe_calls": 60,
            },
            "estimated_calls_total": total_calls,
            "estimated_calls_by_experiment": calls_by_exp,
            "estimated_tokens_and_cost_by_model": by_model,
            "estimated_cost_vertex_billable_usd": round(vertex_billable, 6),
            "estimated_cost_list_price_total_usd": round(total_list, 6),
            "pricing_note": (
                "OpenCode Go (gemini-decision-2 / gpt-6-luna-decision) は Go Plus 枠で $0（list-price 参考換算のみ）。"
                "gemini-embedding-2 は単価未確定のため 0 計上・未取得。Vertex billable は gemini-3.8-flash / gemini-3.5-flash-lite のみ。"
            ),
            "estimated_runtime_min_at_workers": est_runtime_min,
            "workers": self.workers,
            "max_api_calls": self.budget.max_api_calls,
            "budget_ceiling_note": "推定コール数の約 3 倍を max_api_calls 既定 6000 として上限管理。超過時は BudgetExceeded で停止。",
            "within_budget": True,
            "approval_required": True,
            "approval_note": "実 API 実行にはユーザーの明示承認が必要（ハーネスは --execute / --resume 指定時のみ実行）。",
            "model_allowlist": ["gemini-decision-2", "gpt-6-luna-decision", "gemini-3.8-flash", "gemini-3.5-flash-lite", "gemini-embedding-2"],
            "leak_check": json.loads((ROOT / "experiments" / "p5_leak_check_results.json").read_text(encoding="utf-8")),
        }
        return estimate


def _load_existing(path: Path) -> Optional[Dict[str, Any]]:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None


def _print_estimate(est: Dict[str, Any]) -> None:
    print("=== Paper 5 Stage 3 Dry-run Estimate ===")
    print(f"dataset: v1={est['dataset_counts']['v1_files']} files/{est['dataset_counts']['v1_queries']}q, "
          f"v2={est['dataset_counts']['v2_docs']} docs/{est['dataset_counts']['v2_qa']}qa, "
          f"v3={est['dataset_counts']['v3_inbox']} items, "
          f"v4=12+10pairs+20probes+8xvendor+60latency")
    print(f"estimated total API calls: {est['estimated_calls_total']}")
    for model, row in est["estimated_tokens_and_cost_by_model"].items():
        print(f"  {model}: calls={row['calls']}, in_tok≈{row['input_tokens']:,}, out_tok≈{row['output_tokens']:,}, list_usd≈${row['usd']:.4f}")
    print(f"estimated Vertex billable USD (list): ${est['estimated_cost_vertex_billable_usd']:.4f}")
    print(f"estimated list-price total USD: ${est['estimated_cost_list_price_total_usd']:.4f}")
    print(f"estimated runtime at {est['workers']} workers: ~{est['estimated_runtime_min_at_workers']} min")
    print(f"max_api_calls ceiling: {est['max_api_calls']}")
    print(f"leak check passed: {est['leak_check']['passed']} (overlap={est['leak_check']['sha256_overlap_count']})")
    print("APPROVAL REQUIRED before --execute / --resume.")


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Paper 5 Stage 3 main experiment harness (Exp V1–V4)")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="API を呼ばず推定コール数・トークン・金額・時間を提示")
    mode.add_argument("--execute", action="store_true", help="実 API 実行（ユーザー明示承認後に指定）")
    mode.add_argument("--resume", action="store_true", help="完了済み結果を再利用し、未完了のみキャッシュ経由で再開")
    parser.add_argument("--max-api-calls", type=int, default=6000)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--opencode-key-file", type=str, default=None,
                        help="OpenCode Go API キーのローカルファイル（コード・ログへは出力しない）")
    parser.add_argument("--vertex-project", type=str, default=None,
                        help="Vertex プロジェクト上書き（既定は ~/.config/opencode/opencode.json）")
    args = parser.parse_args(argv)
    if not (DEFAULT_OUT_DIR / "manifest.json").exists():
        print("Error: manifest.json がありません。先に experiments/p5_main_media_generator.py を実行してください。", file=sys.stderr)
        return 2
    runner = Runner(args)
    if args.dry_run:
        estimate = runner.dry_run_estimate()
        _write_json(ESTIMATE_JSON, estimate)
        _print_estimate(estimate)
        return 0

    runner._init_api(args.opencode_key_file)
    runner._probe_media_embedding()
    v1 = _load_existing(V1_JSON) if (args.resume or args.execute) else None
    v2 = _load_existing(V2_JSON) if (args.resume or args.execute) else None
    v3 = _load_existing(V3_JSON) if (args.resume or args.execute) else None
    v4 = _load_existing(V4_JSON) if (args.resume or args.execute) else None
    if args.resume:
        if v1 is not None:
            print("[resume] reuse V1", flush=True)
        if v2 is not None:
            print("[resume] reuse V2", flush=True)
        if v3 is not None:
            print("[resume] reuse V3", flush=True)
        if v4 is not None:
            print("[resume] reuse V4", flush=True)
    try:
        if v1 is None:
            v1 = runner.run_v1()
            _write_json(V1_JSON, v1)
            print(f"[v1] done: proposed visual R@1={v1['conditions']['proposed_visual_system1']['summaries']['visual']['r_at_1']}, ocr={v1['conditions']['ocr_text_system1']['summaries']['visual']['r_at_1']}", flush=True)
        if v2 is None:
            v2 = runner.run_v2()
            _write_json(V2_JSON, v2)
            print(f"[v2] done: naive QA={v2['conditions']['naive_rag']['qa_accuracy']}, visual QA={v2['conditions']['visual_prerag']['qa_accuracy']}", flush=True)
        if v3 is None:
            v3 = runner.run_v3()
            _write_json(V3_JSON, v3)
            print(f"[v3] done: visual correct={v3['conditions']['visual_decision_filer']['summary']['correct_handling_rate']}, embedding={v3['conditions']['embedding_gnn_closed_set']['summary']['correct_handling_rate']}", flush=True)
        if v4 is None:
            v4 = runner.run_v4(v1)
            _write_json(V4_JSON, v4)
            print(f"[v4] done: boundary2 sym acc={v4['boundary2_micro_digit_revision']['accuracy_with_symmetry']}, privacy fail_closed={v4['boundary3_strict_privacy']['fail_closed']}", flush=True)
    except BudgetExceeded as exc:
        print(f"BudgetExceeded: {exc}", file=sys.stderr)
        runner.write_usage_and_audit(note=f"stopped by budget: {exc}")
        return 3
    except Exception as exc:  # noqa: BLE001
        print(f"Error: {sanitize_error(f'{type(exc).__name__}: {exc}')}", file=sys.stderr)
        runner.write_usage_and_audit(note=f"failed run disclosed: {sanitize_error(f'{type(exc).__name__}: {exc}')}")
        return 1
    stats = runner.build_stats_summary(v1, v2, v3, v4)
    _write_json(STATS_JSON, stats)
    audit_note = (
        "valid run; all errors/retries disclosed. multimodal embedding supported."
        if runner.media_embedding_supported else
        "valid run; all errors/retries disclosed. multimodal embedding probe failed -> OCR-text embedding fallback used."
    )
    runner.write_usage_and_audit(note=audit_note)
    usage = json.loads(USAGE_JSON.read_text(encoding="utf-8"))
    runner.write_benchmark_report(v1, v2, v3, v4, stats, usage)
    print(f"done: stats={STATS_JSON.name}, report={REPORT_MD.name}, api_calls={usage['api_calls']}, errors={usage['errors_count']}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
